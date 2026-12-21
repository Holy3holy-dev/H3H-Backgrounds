"""
Модуль загрузки медиафайлов (видеофоны, видеоиконки, JPG-превью)
в отдельное хранилище GitHub Releases (Holy3holy-dev/H3H-Media-Storage).

Заменяет Google Drive для Telegram-бота, H3H Studio и всех харвестеров.
Автоматически распределяет ассеты по релизам (до 900 файлов на релиз)
и загружает компактные JPG-превью в папку previews/ через GitHub Contents API.
"""

import base64
import hashlib
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

import requests

from .github_publisher import GitHubPublisher


class GitHubMediaStorage:
    STORAGE_OWNER = "Holy3holy-dev"
    STORAGE_REPO = "H3H-Media-Storage"
    STORAGE_FULL = f"{STORAGE_OWNER}/{STORAGE_REPO}"
    MAX_ASSETS_PER_RELEASE = 900

    @classmethod
    def _headers(cls, token: str) -> Dict[str, str]:
        return {
            "Authorization": f"token {token.strip()}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "H3H-Media-Storage/1.0",
        }

    @classmethod
    def _get_token(cls, token: Optional[str] = None) -> str:
        if token and token.strip():
            return token.strip()
        tok, _ = GitHubPublisher.get_stored_credentials()
        if tok:
            return tok.strip()
        try:
            from tg_bot.config import GITHUB_TOKEN
            if GITHUB_TOKEN:
                return GITHUB_TOKEN.strip()
        except Exception:
            pass
        raise ValueError("GitHub token не найден для загрузки в H3H-Media-Storage")

    @classmethod
    def _find_or_create_active_release(cls, bucket: str, token: str) -> Dict[str, Any]:
        """
        Находит последний релиз формата media-{bucket}-XX с количеством ассетов < MAX_ASSETS_PER_RELEASE,
        либо создаёт следующий по номеру релиз.
        """
        prefix = f"media-{bucket}-"
        headers = cls._headers(token)
        matching = []
        page = 1
        while True:
            r = requests.get(
                f"https://api.github.com/repos/{cls.STORAGE_FULL}/releases",
                headers=headers,
                params={"per_page": 100, "page": page},
                timeout=20,
            )
            r.raise_for_status()
            batch = r.json()
            if not batch:
                break
            for rel in batch:
                tag = rel.get("tag_name", "")
                if tag.startswith(prefix):
                    try:
                        num = int(tag[len(prefix):])
                        matching.append((num, rel))
                    except ValueError:
                        pass
            if len(batch) < 100:
                break
            page += 1

        matching.sort(key=lambda x: x[0])
        if matching:
            last_num, last_rel = matching[-1]
            # Точная проверка заполненности: проверяем 9-ю страницу по 100 ассетов (801..900)
            # Если на ней меньше 100 элементов, в релизе точно < 900 файлов (экономия API-запросов)
            rid = last_rel["id"]
            r_page = requests.get(
                f"https://api.github.com/repos/{cls.STORAGE_FULL}/releases/{rid}/assets",
                headers=headers,
                params={"per_page": 100, "page": cls.MAX_ASSETS_PER_RELEASE // 100},
                timeout=20,
            )
            if r_page.status_code == 200 and len(r_page.json()) < 100:
                return last_rel
            next_num = last_num + 1
        else:
            next_num = 1

        new_tag = f"{prefix}{next_num:02d}"
        payload = {
            "tag_name": new_tag,
            "name": f"H3H Media Storage ({new_tag})",
            "body": f"Automated media asset storage pack `{new_tag}` for H3H-Backgrounds & H3H-AfterDark.",
            "draft": False,
            "prerelease": False,
        }
        r_new = requests.post(
            f"https://api.github.com/repos/{cls.STORAGE_FULL}/releases",
            headers=headers,
            json=payload,
            timeout=20,
        )
        r_new.raise_for_status()
        return r_new.json()

    @classmethod
    def _generate_preview_jpg(cls, video_path: Path) -> Optional[Path]:
        """Нарезает компактное 640x360 JPG-превью рядом с видеофайлом."""
        jpg_path = video_path.with_suffix(".preview.jpg")
        for ss in ("1.5", "0"):
            cmd = [
                "ffmpeg", "-y", "-nostdin", "-v", "error",
                "-ss", ss, "-i", str(video_path),
                "-vframes", "1",
                "-vf", "scale=640:-2",
                "-q:v", "6",
                str(jpg_path),
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if jpg_path.exists() and jpg_path.stat().st_size > 1000:
                return jpg_path
        return None

    @classmethod
    def _upload_preview_to_repo(cls, jpg_path: Path, asset_stem: str, token: str) -> Optional[str]:
        """Заливает JPG-превью в previews/{asset_stem}.jpg через GitHub Contents API."""
        rel_path = f"previews/{asset_stem}.jpg"
        api_url = f"https://api.github.com/repos/{cls.STORAGE_FULL}/contents/{rel_path}"
        headers = cls._headers(token)

        existing_sha = None
        try:
            r_get = requests.get(api_url, headers=headers, timeout=15)
            if r_get.status_code == 200:
                existing_sha = r_get.json().get("sha")
        except Exception:
            pass

        content_b64 = base64.b64encode(jpg_path.read_bytes()).decode("ascii")
        payload: Dict[str, Any] = {
            "message": f"chore(previews): add {asset_stem}.jpg",
            "content": content_b64,
            "branch": "main",
        }
        if existing_sha:
            payload["sha"] = existing_sha

        try:
            r_put = requests.put(api_url, headers=headers, json=payload, timeout=30)
            if r_put.status_code in (200, 201):
                return f"https://raw.githubusercontent.com/{cls.STORAGE_FULL}/main/{rel_path}"
        except Exception:
            pass
        return None

    @classmethod
    def upload_file(
        cls,
        file_path: Path,
        bucket: str = "main",
        token: Optional[str] = None,
        generate_preview: bool = True,
    ) -> Dict[str, Any]:
        """
        Загружает MP4 в актуальный релиз H3H-Media-Storage (bucket: 'main' | 'ad' | 'icons').
        Возвращает словарь в формате, совместимом с GoogleDriveClient.upload_file:
        {id, fileId, name, size, directUrl, previewUrl, releaseTag}
        """
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            raise FileNotFoundError(f"Файл не найден: {p}")

        gh_tok = cls._get_token(token)
        rel = cls._find_or_create_active_release(bucket, gh_tok)
        rid = rel["id"]
        tag = rel["tag_name"]

        # Уникальное безопасное имя на основе SHA-256 (чтобы не было коллизий и проблем с кириллицей)
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        short_id = f"gh_{h.hexdigest()[:16]}"
        asset_name = f"{short_id}{p.suffix.lower() or '.mp4'}"

        upload_url = f"https://uploads.github.com/repos/{cls.STORAGE_FULL}/releases/{rid}/assets?name={asset_name}"
        headers = {**cls._headers(gh_tok), "Content-Type": "video/mp4"}

        dl_url = None
        last_err = None
        for attempt in range(1, 5):
            try:
                with open(p, "rb") as fh:
                    r = requests.post(upload_url, headers=headers, data=fh, timeout=(20, 180))
                if r.status_code in (200, 201):
                    dl_url = r.json().get("browser_download_url") or (
                        f"https://github.com/{cls.STORAGE_FULL}/releases/download/{tag}/{asset_name}"
                    )
                    break
                if r.status_code == 422 and "already_exists" in r.text:
                    dl_url = f"https://github.com/{cls.STORAGE_FULL}/releases/download/{tag}/{asset_name}"
                    break
                last_err = f"HTTP {r.status_code}: {r.text[:200]}"
                time.sleep(min(20, 3 * attempt))
            except Exception as e:
                last_err = str(e)
                time.sleep(min(20, 3 * attempt))

        if not dl_url:
            raise RuntimeError(f"Не удалось загрузить {p.name} в GitHub Releases ({tag}): {last_err}")

        preview_url = ""
        if generate_preview and bucket != "icons":
            jpg_tmp = cls._generate_preview_jpg(p)
            if jpg_tmp:
                try:
                    preview_url = cls._upload_preview_to_repo(jpg_tmp, short_id, gh_tok) or ""
                finally:
                    jpg_tmp.unlink(missing_ok=True)

        size_bytes = p.stat().st_size
        return {
            "id": short_id,
            "fileId": short_id,
            "name": asset_name,
            "size": size_bytes,
            "directUrl": dl_url,
            "previewUrl": preview_url,
            "releaseTag": tag,
        }
