"""
SteamGridDB API v2 Client и HEVC-конвертер для 4IFIR / Latitude (Nintendo Switch).

Парсит анимированные обложки SteamGridDB (APNG и анимированный WebP/WebM):
- Heroes (1920x620 / 3840x1240) и широкие Grids (920x430 / 460x215) -> 1280x720 30fps HEVC (hvc1)
- Квадратные Grids (512x512 / 1024x1024) и портретные Grids (600x900) -> 256x256 30fps HEVC (hvc1)

Компактный HEVC декодируется аппаратно (NVDEC) в Latitude без тормозов,
в отличие от тяжёлых APNG / animated WebP.
"""

import hashlib
import json
import logging
import os
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _detect_local_proxy() -> Optional[str]:
    """Автоматически определяет локальный HTTP-прокси, если он запущен."""
    for env_key in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        val = (os.getenv(env_key) or "").strip()
        if val:
            return val
    for port in (10809, 10808, 7890, 2080, 1080):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return f"http://127.0.0.1:{port}"
        except OSError:
            continue
    return None


def _build_direct_opener() -> urllib.request.OpenerDirector:
    """Прямое соединение без системных/локальных прокси."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _build_proxy_opener() -> Optional[urllib.request.OpenerDirector]:
    """Резервный opener через локальный HTTP-прокси (только при сбое прямого канала)."""
    proxy = _detect_local_proxy()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    return None


def _probe_video_info(video_path: Path) -> Dict[str, Any]:
    """Снимает метаданные видеофайла через ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,codec_tag_string,width,height,r_frame_rate,duration,nb_frames",
        "-show_entries", "format=duration,size",
        "-of", "json",
        str(video_path),
    ]
    try:
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=15)
        if res.returncode != 0:
            return {}
        data = json.loads(res.stdout)
        streams = data.get("streams") or []
        fmt = data.get("format") or {}
        st = streams[0] if streams else {}
        dur = 0.0
        for cand in (st.get("duration"), fmt.get("duration")):
            try:
                if cand and float(cand) > 0:
                    dur = float(cand)
                    break
            except (ValueError, TypeError):
                pass
        return {
            "codec": str(st.get("codec_name", "")).lower(),
            "codec_tag": str(st.get("codec_tag_string", "")).lower(),
            "width": int(st.get("width") or 0),
            "height": int(st.get("height") or 0),
            "duration": round(dur, 2),
            "size_bytes": video_path.stat().st_size if video_path.exists() else 0,
        }
    except Exception:
        return {}


def _prepare_animated_image_bridge(src_path: Path) -> Optional[Path]:
    """
    Проверяет, что WebP/APNG действительно анимированный (минимум 4 кадра).
    Если FFmpeg не умеет нативно читать этот WebP/APNG (возвращает 0 кадров или ошибку),
    распаковывает кадры через Pillow в промежуточный MP4-мост.
    Возвращает путь для подачи в FFmpeg, либо None если файл статичный/битый.
    """
    ext = src_path.suffix.lower()
    if ext not in (".webp", ".png", ".gif"):
        return src_path

    # 1. Проверяем анимацию через Pillow
    im_info = None
    try:
        from PIL import Image, ImageSequence

        im = Image.open(src_path)
        n_frames = int(getattr(im, "n_frames", 1) or 1)
        is_anim = bool(getattr(im, "is_animated", False)) or n_frames >= 2
        if not is_anim or n_frames < 4:
            logger.info("Skipping static or too-short image (%d frames): %s", n_frames, src_path.name)
            return None
        im_info = (im, n_frames)
    except Exception as e:
        logger.debug("Pillow inspection fallback for %s: %s", src_path.name, e)

    # 2. Проверяем нативное декодирование FFmpeg (2 кадра)
    probe_cmd = [
        "ffmpeg", "-v", "info", "-i", str(src_path),
        "-frames:v", "2", "-f", "null", "-",
    ]
    try:
        pr = subprocess.run(probe_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        stderr_txt = pr.stderr.decode("utf-8", errors="ignore")
        if (
            pr.returncode == 0
            and "Skipping unsupported chunk" not in stderr_txt
            and "Output file is empty" not in stderr_txt
            and "frame=    0 " not in stderr_txt
            and "encoded 0 frames" not in stderr_txt
        ):
            return src_path
    except Exception:
        pass

    # 3. Fallback-мост через Pillow -> rawvideo pipe -> промежуточный MP4
    if im_info is None:
        return src_path
    try:
        from PIL import ImageSequence

        im, _ = im_info
        w, h = im.size
        w = max(2, w - (w % 2))
        h = max(2, h - (h % 2))
        durations = []
        for fr in ImageSequence.Iterator(im):
            durations.append(max(16, int(fr.info.get("duration", 40) or 40)))
        avg_ms = sum(durations) / max(1, len(durations))
        fps = max(10.0, min(60.0, 1000.0 / avg_ms))
        im.seek(0)

        bridge_mp4 = src_path.with_suffix(".anim_bridge.mp4")
        ff = subprocess.Popen(
            [
                "ffmpeg", "-y", "-nostdin",
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{w}x{h}", "-r", f"{fps:.2f}",
                "-i", "pipe:0",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "14",
                "-pix_fmt", "yuv420p", str(bridge_mp4),
            ],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        assert ff.stdin is not None
        for fr in ImageSequence.Iterator(im):
            rgb = fr.convert("RGB")
            if rgb.size != (w, h):
                rgb = rgb.resize((w, h))
            ff.stdin.write(rgb.tobytes())
        ff.stdin.close()
        ff.wait(timeout=120)
        if ff.returncode == 0 and bridge_mp4.exists() and bridge_mp4.stat().st_size > 4096:
            return bridge_mp4
    except Exception as e:
        logger.warning("Pillow bridge failed for %s: %s", src_path.name, e)
    return None


class SteamGridDBClient:
    BASE_URL = "https://www.steamgriddb.com/api/v2"
    DEFAULT_API_KEY = "4200e73768d97fa592e9d9b7eed012fb"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = api_key.strip() if api_key else self.DEFAULT_API_KEY
        self._direct_opener = _build_direct_opener()
        self._proxy_opener = _build_proxy_opener()
        self.had_network_error = False

    def reset_error_flag(self) -> None:
        """Сбрасывает флаг сетевой ошибки перед обработкой следующей игры."""
        self.had_network_error = False

    def _get_headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) H3H-HEVC-Harvester/1.7",
            "Accept": "application/json",
            "Connection": "close",
        }

    def _fetch_json_with_retry(self, url: str, retries: int = 2) -> Optional[Dict[str, Any]]:
        openers = [self._direct_opener]
        if self._proxy_opener is not None:
            openers.append(self._proxy_opener)

        last_err: Optional[Exception] = None
        for attempt in range(retries + 1):
            opener = openers[0] if attempt < retries else openers[-1]
            req = urllib.request.Request(url, headers=self._get_headers())
            try:
                with opener.open(req, timeout=25) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as he:
                if he.code == 429:
                    time.sleep(3 + attempt * 2)
                    continue
                if he.code in (400, 401, 403, 404):
                    return None
                last_err = he
                time.sleep(1.0)
            except Exception as e:
                last_err = e
                time.sleep(1.0)

        self.had_network_error = True
        logger.warning("SteamGridDB request failed after %d retries: %s (%s)", retries, url, last_err)
        return None

    def search_game(self, query: str) -> List[Dict[str, Any]]:
        """Поиск игры в SteamGridDB по названию."""
        if not query or not query.strip():
            return []
        term = urllib.parse.quote(query.strip(), safe="")
        url = f"{self.BASE_URL}/search/autocomplete/{term}"
        data = self._fetch_json_with_retry(url)
        if data and data.get("success"):
            return data.get("data", [])
        return []

    def _fetch_paginated_animated(self, base_endpoint: str, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Забирает до max_pages страниц анимированных ассетов (до 50 на страницу)."""
        all_items: List[Dict[str, Any]] = []
        seen_urls = set()
        sep = "&" if "?" in base_endpoint else "?"
        for page in range(max_pages):
            url = f"{base_endpoint}{sep}page={page}"
            data = self._fetch_json_with_retry(url)
            if not data or not data.get("success"):
                break
            batch = data.get("data", []) or []
            if not batch:
                break
            for item in batch:
                u = item.get("url", "")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    all_items.append(item)
            if len(batch) < 50:
                break
        return all_items

    def get_animated_heroes(self, game_id: int, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Анимированные Heroes (1920x620 / 3840x1240) — лучший источник для 16:9 фонов."""
        endpoint = f"{self.BASE_URL}/heroes/game/{game_id}?types=animated&nsfw=false&epilepsy=false&humor=false"
        return self._fetch_paginated_animated(endpoint, max_pages=max_pages)

    def get_animated_wide_grids(self, game_id: int, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Анимированные широкие Grids (920x430, 460x215) — второй источник для 16:9 фонов."""
        endpoint = f"{self.BASE_URL}/grids/game/{game_id}?types=animated&dimensions=920x430,460x215&nsfw=false&epilepsy=false&humor=false"
        return self._fetch_paginated_animated(endpoint, max_pages=max_pages)

    def get_animated_square_grids(self, game_id: int, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Анимированные квадратные Grids (512x512, 1024x1024) — идеальны для 256x256 видеоиконок."""
        endpoint = f"{self.BASE_URL}/grids/game/{game_id}?types=animated&dimensions=512x512,1024x1024&nsfw=false&epilepsy=false&humor=false"
        return self._fetch_paginated_animated(endpoint, max_pages=max_pages)

    def get_animated_portrait_grids(self, game_id: int, max_pages: int = 2) -> List[Dict[str, Any]]:
        """Анимированные портретные Grids (600x900) — резервный источник для 256x256 видеоиконок."""
        endpoint = f"{self.BASE_URL}/grids/game/{game_id}?types=animated&dimensions=600x900&nsfw=false&epilepsy=false&humor=false"
        return self._fetch_paginated_animated(endpoint, max_pages=max_pages)

    def get_animated_grids(self, game_id: int) -> List[Dict[str, Any]]:
        """Все анимированные Grids (совместимость со Studio)."""
        url = f"{self.BASE_URL}/grids/game/{game_id}?types=animated"
        data = self._fetch_json_with_retry(url)
        if data and data.get("success"):
            return data.get("data", [])
        return []

    def _download_raw(self, art_url: str, dst_path: Path, timeout: int = 60) -> bool:
        openers = [self._direct_opener]
        if self._proxy_opener is not None:
            openers.append(self._proxy_opener)

        last_err: Optional[Exception] = None
        for attempt in range(3):
            opener = openers[0] if attempt < 2 else openers[-1]
            req = urllib.request.Request(
                art_url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    "Connection": "close",
                },
            )
            try:
                with opener.open(req, timeout=timeout) as resp:
                    data = resp.read()
                if not data or len(data) < 1024:
                    return False
                dst_path.write_bytes(data)
                return True
            except urllib.error.HTTPError as he:
                if he.code in (400, 403, 404, 410):
                    # Файл удалён с CDN SteamGridDB — не помечаем как обрыв сети, чтобы не зацикливать очередь
                    logger.info("Dead CDN asset (%d) skipped: %s", he.code, art_url)
                    return False
                last_err = he
                time.sleep(1.2)
            except Exception as e:
                last_err = e
                time.sleep(1.2)

        self.had_network_error = True
        logger.warning("Download failed for %s: %s", art_url, last_err)
        return False

    def download_and_convert_hevc(
        self,
        art_url: str,
        output_mp4_path: Path,
        max_duration_sec: float = 20.0,
        codec: str = "hevc",
        crf: int = 21,
    ) -> Optional[Dict[str, Any]]:
        """
        Скачивает анимированный Hero/Wide Grid (APNG/WebP/WebM) и кодирует в
        компактный 1280x720 30fps HEVC (hvc1, yuv420p, +faststart) без чёрных полос
        для аппаратного декодирования NVDEC в Latitude / 4IFIR.
        """
        output_mp4_path = Path(output_mp4_path)
        output_mp4_path.parent.mkdir(parents=True, exist_ok=True)

        ext = art_url.split("?")[0].rsplit(".", 1)[-1].lower()
        if ext not in ("webp", "webm", "gif", "mp4", "png"):
            ext = "webp"

        temp_base = Path(r"H:\H3H_Backgrounds\temp")
        custom_dir = str(temp_base) if temp_base.exists() else None
        with tempfile.NamedTemporaryFile(suffix=f".{ext}", dir=custom_dir, delete=False) as tmp_in:
            tmp_in_path = Path(tmp_in.name)

        bridge_path: Optional[Path] = None
        try:
            if not self._download_raw(art_url, tmp_in_path):
                return None

            effective_src = _prepare_animated_image_bridge(tmp_in_path)
            if effective_src is None:
                return None
            if effective_src != tmp_in_path:
                bridge_path = effective_src

            is_hevc = codec.lower() in ("hevc", "h265")
            vf = "scale=1280:720:force_original_aspect_ratio=increase:flags=lanczos,crop=1280:720,fps=30,format=yuv420p"
            cmd = [
                "ffmpeg", "-y", "-nostdin",
                "-i", str(effective_src),
                "-t", str(max_duration_sec),
                "-vf", vf,
                "-an", "-sn", "-dn",
                "-movflags", "+faststart",
            ]
            if is_hevc:
                cmd.extend([
                    "-c:v", "libx265",
                    "-preset", "fast",
                    "-crf", str(crf),
                    "-maxrate", "2500k",
                    "-bufsize", "5000k",
                    "-x265-params", "no-info=1:no-open-gop=1",
                    "-tag:v", "hvc1",
                    str(output_mp4_path),
                ])
            else:
                cmd.extend([
                    "-c:v", "libx264",
                    "-preset", "fast",
                    "-profile:v", "high",
                    "-level", "4.1",
                    "-crf", str(crf),
                    "-maxrate", "3500k",
                    "-bufsize", "7000k",
                    str(output_mp4_path),
                ])

            res = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=180)
            if res.returncode != 0 or not output_mp4_path.exists() or output_mp4_path.stat().st_size < 16384:
                logger.warning("FFmpeg error converting %s: %s", art_url, (res.stderr or "")[-300:])
                return None

            info = _probe_video_info(output_mp4_path)
            if info.get("duration", 0.0) < 0.4 or info.get("width") != 1280 or info.get("height") != 720:
                logger.warning("Invalid converted background %s: %s", art_url, info)
                output_mp4_path.unlink(missing_ok=True)
                return None

            info["sha256"] = hashlib.sha256(output_mp4_path.read_bytes()).hexdigest().upper()
            info["raw_bytes"] = tmp_in_path.stat().st_size
            info["codec"] = "hevc" if is_hevc else "h264"
            return info
        finally:
            if bridge_path and bridge_path.exists():
                bridge_path.unlink(missing_ok=True)
            if tmp_in_path.exists():
                try:
                    tmp_in_path.unlink()
                except OSError:
                    pass

    def download_and_convert_icon_hevc(
        self,
        art_url: str,
        output_mp4_path: Path,
        is_portrait: bool = False,
        max_duration_sec: float = 8.0,
        crf: int = 21,
    ) -> Optional[Dict[str, Any]]:
        """
        Скачивает анимированный Square/Portrait Grid (APNG/WebP/WebM) и кодирует
        в компактную видеоиконку 256x256 30fps HEVC (hvc1) для 4IFIR / Latitude.
        """
        output_mp4_path = Path(output_mp4_path)
        output_mp4_path.parent.mkdir(parents=True, exist_ok=True)

        ext = art_url.split("?")[0].rsplit(".", 1)[-1].lower()
        if ext not in ("webp", "webm", "gif", "mp4", "png"):
            ext = "webp"

        temp_base = Path(r"H:\H3H_Backgrounds\temp")
        custom_dir = str(temp_base) if temp_base.exists() else None
        with tempfile.NamedTemporaryFile(suffix=f".{ext}", dir=custom_dir, delete=False) as tmp_in:
            tmp_in_path = Path(tmp_in.name)

        bridge_path: Optional[Path] = None
        try:
            if not self._download_raw(art_url, tmp_in_path):
                return None

            effective_src = _prepare_animated_image_bridge(tmp_in_path)
            if effective_src is None:
                return None
            if effective_src != tmp_in_path:
                bridge_path = effective_src

            if is_portrait:
                # Верхне-центральный кроп портретной обложки 600x900, чтобы не срезать голову персонажа/логотип
                vf = "crop=iw:iw:0:trunc((ih-iw)*0.22),scale=256:256:flags=lanczos,fps=30,format=yuv420p"
            else:
                vf = "crop=min(iw\\,ih):min(iw\\,ih),scale=256:256:flags=lanczos,fps=30,format=yuv420p"

            cmd = [
                "ffmpeg", "-y", "-nostdin",
                "-i", str(effective_src),
                "-t", str(max_duration_sec),
                "-vf", vf,
                "-an", "-sn", "-dn",
                "-c:v", "libx265",
                "-preset", "fast",
                "-crf", str(crf),
                "-maxrate", "900k",
                "-bufsize", "1800k",
                "-x265-params", "no-info=1:no-open-gop=1",
                "-tag:v", "hvc1",
                "-movflags", "+faststart",
                str(output_mp4_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
            if res.returncode != 0 or not output_mp4_path.exists() or output_mp4_path.stat().st_size < 5000:
                logger.warning("FFmpeg icon error for %s: %s", art_url, (res.stderr or "")[-300:])
                return None

            info = _probe_video_info(output_mp4_path)
            if info.get("duration", 0.0) < 0.4 or info.get("width") != 256 or info.get("height") != 256:
                output_mp4_path.unlink(missing_ok=True)
                return None

            info["raw_bytes"] = tmp_in_path.stat().st_size
            info["codec"] = "hevc"
            return info
        finally:
            if bridge_path and bridge_path.exists():
                bridge_path.unlink(missing_ok=True)
            if tmp_in_path.exists():
                try:
                    tmp_in_path.unlink()
                except OSError:
                    pass

    def download_and_convert(
        self,
        art_url: str,
        output_mp4_path: Path,
        max_duration_sec: float = 20.0,
        codec: str = "hevc",
    ) -> bool:
        """Совместимый с H3H Studio метод (по умолчанию кодирует в компактный HEVC)."""
        return self.download_and_convert_hevc(
            art_url=art_url,
            output_mp4_path=output_mp4_path,
            max_duration_sec=max_duration_sec,
            codec=codec,
        ) is not None
