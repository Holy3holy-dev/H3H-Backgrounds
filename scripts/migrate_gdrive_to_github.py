"""
Безопасная многофазная миграция видеофонов и видеоиконок с Google Drive
в отдельный публичный репозиторий GitHub Releases (Holy3holy-dev/H3H-Media-Storage).

Фазы:
  1. --phase download        : Выкачать все уникальные файлы с Google Drive на H:\\h3h_migration_backup\\files
  2. --phase previews        : Нарезать лёгкие 640x360 JPG-превью и запушить их в H3H-Media-Storage/previews/
  3. --phase upload          : Залить все MP4 в GitHub Releases батчами по 900 файлов на релиз
  4. --phase update-catalog  : Обновить catalog.json и catalog_after_dark.json, проверить ссылки и пересобрать .gz
  5. --phase all             : Последовательно выполнить все фазы
"""

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "studio"))

from h3h_studio.core.github_publisher import GitHubPublisher
from h3h_studio.core.google_drive import GoogleDriveHelper
from tg_bot.config import detect_local_proxy

PROXY_URL = detect_local_proxy()

STORAGE_OWNER = "Holy3holy-dev"
STORAGE_REPO = "H3H-Media-Storage"
STORAGE_FULL = f"{STORAGE_OWNER}/{STORAGE_REPO}"

BACKUP_ROOT = Path(r"H:\h3h_migration_backup")
FILES_DIR = BACKUP_ROOT / "files"
PREVIEWS_DIR = BACKUP_ROOT / "previews"
REPO_CLONE_DIR = BACKUP_ROOT / "repo_storage"
MANIFEST_PATH = BACKUP_ROOT / "migration_manifest.json"
UPLOAD_STATE_PATH = BACKUP_ROOT / "upload_state.json"
DOWNLOAD_ERRORS_PATH = BACKUP_ROOT / "download_errors.json"

MAIN_CATALOG = PROJECT_ROOT / "catalog" / "data" / "catalog.json"
AD_CATALOG = PROJECT_ROOT / "catalog" / "data" / "catalog_after_dark.json"

MAX_ASSETS_PER_RELEASE = 900


def extract_gd_id(url: str) -> Optional[str]:
    if not url or "drive.google.com" not in url:
        return None
    m = re.search(r"(?:id=|/d/)([a-zA-Z0-9_-]{15,})", url)
    return m.group(1) if m else None


def get_proxies() -> Optional[Dict[str, str]]:
    if PROXY_URL:
        return {"http": PROXY_URL, "https": PROXY_URL}
    return None


def build_manifest() -> List[Dict[str, Any]]:
    """Собирает детерминированный список всех уникальных Google Drive ID и назначает им теги релизов."""
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEWS_DIR.mkdir(parents=True, exist_ok=True)

    items_by_id: Dict[str, Dict[str, Any]] = {}

    def scan_catalog(cat_path: Path, bucket: str):
        data = json.loads(cat_path.read_text(encoding="utf-8"))
        for g in data.get("games", []):
            for v in g.get("variants", []):
                gid = extract_gd_id(v.get("url", ""))
                if gid:
                    if gid not in items_by_id:
                        items_by_id[gid] = {
                            "id": gid,
                            "bucket": bucket,  # main | ad
                            "sizeBytes": int(v.get("sizeBytes") or 0),
                            "needsPreview": True,
                        }
                    else:
                        items_by_id[gid]["needsPreview"] = True
                igid = extract_gd_id(v.get("iconUrl", ""))
                if igid:
                    if igid not in items_by_id:
                        items_by_id[igid] = {
                            "id": igid,
                            "bucket": "icons",
                            "sizeBytes": int(v.get("iconSizeBytes") or 0),
                            "needsPreview": False,
                        }

    scan_catalog(MAIN_CATALOG, "main")
    scan_catalog(AD_CATALOG, "ad")

    # Группируем и детерминированно сортируем по ID, чтобы при повторном запуске теги не съезжали
    buckets: Dict[str, List[Dict[str, Any]]] = {"main": [], "ad": [], "icons": []}
    for item in items_by_id.values():
        buckets[item["bucket"]].append(item)

    manifest: List[Dict[str, Any]] = []
    for bucket_name in ("icons", "main", "ad"):
        arr = sorted(buckets[bucket_name], key=lambda x: x["id"])
        for idx, item in enumerate(arr):
            part = (idx // MAX_ASSETS_PER_RELEASE) + 1
            item["releaseTag"] = f"media-{bucket_name}-{part:02d}"
            manifest.append(item)

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[*] Манифест сформирован: {len(manifest)} уникальных файлов "
          f"(icons={len(buckets['icons'])}, main={len(buckets['main'])}, ad={len(buckets['ad'])})")
    return manifest


def load_manifest() -> List[Dict[str, Any]]:
    if MANIFEST_PATH.exists():
        return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    return build_manifest()


class GDriveTokenManager:
    def __init__(self):
        self._lock = threading.Lock()
        self._token: Optional[str] = None
        self._ts: float = 0.0
        self.refresh(force=True)

    def get(self) -> str:
        with self._lock:
            if not self._token or (time.time() - self._ts) > 2400:
                self._refresh_locked()
            return self._token or ""

    def refresh(self, force: bool = False) -> str:
        with self._lock:
            if force or not self._token or (time.time() - self._ts) > 30:
                self._refresh_locked()
            return self._token or ""

    def _refresh_locked(self):
        cfg = GoogleDriveHelper.get_stored_config()
        ref = cfg.get("refresh_token")
        tok = GoogleDriveHelper.refresh_access_token(ref)
        if tok:
            self._token = tok
            self._ts = time.time()


def phase_download(workers: int = 8):
    manifest = build_manifest()
    tok_mgr = GDriveTokenManager()
    if not tok_mgr.get():
        print("[-] Не удалось получить токен Google Drive!")
        sys.exit(1)

    todo = []
    already_ok = 0
    for item in manifest:
        fpath = FILES_DIR / f"{item['id']}.mp4"
        if fpath.exists() and fpath.stat().st_size > 4096:
            already_ok += 1
        else:
            todo.append(item)

    print(f"[*] Фаза 1 (DOWNLOAD): всего={len(manifest)}, уже скачано={already_ok}, осталось={len(todo)}")
    if not todo:
        print("[+] Все файлы уже скачаны локально!")
        return

    errors: Dict[str, str] = {}
    if DOWNLOAD_ERRORS_PATH.exists():
        try:
            errors = json.loads(DOWNLOAD_ERRORS_PATH.read_text(encoding="utf-8"))
        except Exception:
            errors = {}

    lock = threading.Lock()
    stats = {"done": 0, "err": 0, "bytes": 0, "start": time.time()}
    thread_local = threading.local()

    def get_session() -> requests.Session:
        if not hasattr(thread_local, "sess"):
            s = requests.Session()
            if PROXY_URL:
                s.proxies.update(get_proxies())
            s.headers.update({"User-Agent": "H3H-Migrator/1.0"})
            thread_local.sess = s
        return thread_local.sess

    def download_one(item: Dict[str, Any]):
        gid = item["id"]
        dst = FILES_DIR / f"{gid}.mp4"
        tmp = FILES_DIR / f"{gid}.mp4.part"
        url = f"https://www.googleapis.com/drive/v3/files/{gid}?alt=media"
        sess = get_session()

        last_err = ""
        for attempt in range(1, 5):
            try:
                token = tok_mgr.get()
                with sess.get(url, headers={"Authorization": f"Bearer {token}"}, stream=True, timeout=(15, 90)) as r:
                    if r.status_code == 401:
                        tok_mgr.refresh(force=True)
                        continue
                    if r.status_code == 404:
                        last_err = "HTTP 404 Not Found"
                        break
                    if r.status_code in (403, 429, 500, 502, 503, 504):
                        last_err = f"HTTP {r.status_code}: {r.text[:120]}"
                        time.sleep(min(20, 2 ** attempt))
                        continue
                    r.raise_for_status()

                    ctype = r.headers.get("Content-Type", "").lower()
                    if "text/html" in ctype:
                        last_err = f"Unexpected HTML response ({ctype})"
                        time.sleep(2)
                        continue

                    written = 0
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(chunk_size=262144):
                            if chunk:
                                f.write(chunk)
                                written += len(chunk)

                    if written < 2048:
                        last_err = f"File too small ({written} bytes)"
                        if tmp.exists():
                            tmp.unlink(missing_ok=True)
                        time.sleep(2)
                        continue

                    os.replace(tmp, dst)
                    with lock:
                        stats["done"] += 1
                        stats["bytes"] += written
                        errors.pop(gid, None)
                        if stats["done"] % 50 == 0 or stats["done"] == len(todo):
                            elapsed = max(1.0, time.time() - stats["start"])
                            mb_s = (stats["bytes"] / 1024 / 1024) / elapsed
                            total_done = already_ok + stats["done"]
                            pct = total_done * 100.0 / len(manifest)
                            print(f"[DOWNLOAD] {total_done}/{len(manifest)} ({pct:.1f}%) | "
                                  f"+{stats['done']} ({stats['bytes']/1024/1024/1024:.2f} GB) | "
                                  f"{mb_s:.2f} MB/s | errors={stats['err']}")
                    return
            except Exception as e:
                last_err = f"{type(e).__name__}: {e}"
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
                time.sleep(min(15, 2 * attempt))

        with lock:
            stats["err"] += 1
            errors[gid] = last_err
            if stats["err"] % 10 == 0:
                DOWNLOAD_ERRORS_PATH.write_text(json.dumps(errors, indent=2, ensure_ascii=False), encoding="utf-8")

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(download_one, todo))

    DOWNLOAD_ERRORS_PATH.write_text(json.dumps(errors, indent=2, ensure_ascii=False), encoding="utf-8")
    elapsed = max(1.0, time.time() - stats["start"])
    print(f"[+] Фаза 1 завершена за {elapsed/60:.1f} мин: скачано +{stats['done']} "
          f"({stats['bytes']/1024/1024/1024:.2f} GB), ошибок={stats['err']}")


def phase_previews(workers: int = 8):
    manifest = load_manifest()
    need = [m for m in manifest if m.get("needsPreview") and (FILES_DIR / f"{m['id']}.mp4").exists()]
    todo = [m for m in need if not (PREVIEWS_DIR / f"{m['id']}.jpg").exists()]
    print(f"[*] Фаза 2 (PREVIEWS): нужно={len(need)}, уже готово={len(need)-len(todo)}, нарезать={len(todo)}")

    lock = threading.Lock()
    done_cnt = [0]

    def make_thumb(item: Dict[str, Any]):
        gid = item["id"]
        src = FILES_DIR / f"{gid}.mp4"
        dst = PREVIEWS_DIR / f"{gid}.jpg"
        for ss in ("1.5", "0"):
            cmd = [
                "ffmpeg", "-y", "-nostdin", "-v", "error",
                "-ss", ss, "-i", str(src),
                "-vframes", "1",
                "-vf", "scale=640:-2",
                "-q:v", "6",
                str(dst)
            ]
            subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if dst.exists() and dst.stat().st_size > 1000:
                break
        with lock:
            done_cnt[0] += 1
            if done_cnt[0] % 200 == 0 or done_cnt[0] == len(todo):
                print(f"[PREVIEWS] Нарезано {done_cnt[0]}/{len(todo)}")

    if todo:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(make_thumb, todo))

    # Клонируем и пушим превью в H3H-Media-Storage/previews/ батчами по 1500 файлов
    gh_token, _ = GitHubPublisher.get_stored_credentials()
    repo_url = f"https://x-access-token:{gh_token}@github.com/{STORAGE_FULL}.git"
    git_env = os.environ.copy()
    git_env["GIT_TERMINAL_PROMPT"] = "0"

    def run_git_retry(cmd: List[str], cwd: Optional[str] = None, attempts: int = 5):
        for att in range(1, attempts + 1):
            res = subprocess.run(cmd, cwd=cwd, env=git_env, capture_output=True, text=True)
            if res.returncode == 0:
                return res
            print(f"[!] Git retry {att}/{attempts}: {' '.join(cmd[:3])} -> {res.stderr.strip()[:200]}")
            time.sleep(5 * att)
        raise RuntimeError(f"Git command failed after {attempts} attempts: {' '.join(cmd[:3])}")

    if not (REPO_CLONE_DIR / ".git").exists():
        if REPO_CLONE_DIR.exists():
            shutil.rmtree(REPO_CLONE_DIR, ignore_errors=True)
        REPO_CLONE_DIR.mkdir(parents=True, exist_ok=True)
        run_git_retry(["git", "-c", "http.postBuffer=524288000", "clone", repo_url, str(REPO_CLONE_DIR)])
    else:
        subprocess.run(["git", "pull", "--rebase", repo_url, "main"], cwd=str(REPO_CLONE_DIR), env=git_env, check=False)

    dst_prev_dir = REPO_CLONE_DIR / "previews"
    dst_prev_dir.mkdir(parents=True, exist_ok=True)

    all_jpgs = sorted(PREVIEWS_DIR.glob("*.jpg"))
    to_copy = [p for p in all_jpgs if not (dst_prev_dir / p.name).exists()]
    print(f"[*] Превью к загрузке в git: {len(to_copy)} (всего готово {len(all_jpgs)})")

    batch_size = 1500
    for i in range(0, len(to_copy), batch_size):
        batch = to_copy[i:i + batch_size]
        for p in batch:
            shutil.copy2(p, dst_prev_dir / p.name)
        subprocess.run(["git", "add", "previews/"], cwd=str(REPO_CLONE_DIR), env=git_env, check=True)
        res = subprocess.run(
            ["git", "commit", "-m", f"chore(previews): add batch {i//batch_size + 1} ({len(batch)} thumbnails)"],
            cwd=str(REPO_CLONE_DIR), env=git_env, capture_output=True, text=True
        )
        if res.returncode == 0:
            run_git_retry(
                ["git", "-c", "http.postBuffer=524288000", "push", repo_url, "HEAD:refs/heads/main"],
                cwd=str(REPO_CLONE_DIR)
            )
            print(f"[+] Запушен батч превью {i//batch_size + 1}: +{len(batch)} файлов")

    print("[+] Фаза 2 (PREVIEWS) полностью завершена!")


def gh_api_headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "H3H-Migration",
    }


def ensure_release(sess: requests.Session, token: str, tag: str) -> Dict[str, Any]:
    headers = gh_api_headers(token)
    r = sess.get(f"https://api.github.com/repos/{STORAGE_FULL}/releases/tags/{tag}", headers=headers, timeout=20)
    if r.status_code == 200:
        return r.json()
    payload = {
        "tag_name": tag,
        "name": f"H3H Media Storage ({tag})",
        "body": f"Automated media asset storage pack `{tag}` for H3H-Backgrounds & H3H-AfterDark.",
        "draft": False,
        "prerelease": False,
    }
    r2 = sess.post(f"https://api.github.com/repos/{STORAGE_FULL}/releases", headers=headers, json=payload, timeout=20)
    r2.raise_for_status()
    return r2.json()


def list_release_assets(sess: requests.Session, token: str, release_id: int) -> Dict[str, str]:
    headers = gh_api_headers(token)
    assets: Dict[str, str] = {}
    page = 1
    while True:
        r = sess.get(
            f"https://api.github.com/repos/{STORAGE_FULL}/releases/{release_id}/assets",
            headers=headers, params={"per_page": 100, "page": page}, timeout=20
        )
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        for a in batch:
            assets[a["name"]] = a["browser_download_url"]
        if len(batch) < 100:
            break
        page += 1
    return assets


def phase_upload(workers: int = 4):
    manifest = load_manifest()
    gh_token, _ = GitHubPublisher.get_stored_credentials()
    if not gh_token:
        print("[-] GitHub token не найден!")
        sys.exit(1)

    upload_state: Dict[str, Dict[str, Any]] = {}
    if UPLOAD_STATE_PATH.exists():
        try:
            upload_state = json.loads(UPLOAD_STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            upload_state = {}

    sess = requests.Session()
    if PROXY_URL:
        sess.proxies.update(get_proxies())

    # 0. Ждём сброса основного лимита GitHub API перед стартом, если remaining < 150
    try:
        r_rl = sess.get("https://api.github.com/rate_limit", headers=gh_api_headers(gh_token), timeout=15)
        if r_rl.status_code == 200:
            core = r_rl.json().get("resources", {}).get("core", {})
            rem = int(core.get("remaining", 5000))
            reset_ts = int(core.get("reset", 0))
            if rem < 150:
                wait_s = max(10, reset_ts - int(time.time()) + 15)
                print(f"[RATE LIMIT] Текущий лимит GitHub API: {rem}/5000. Ждём сброса {wait_s}с ({wait_s/60:.1f} мин)...")
                time.sleep(wait_s)
    except Exception as e:
        print(f"[!] Проверка rate_limit: {e}")

    # 1. Группируем по тегам релизов и подтягиваем уже существующие ассеты на GitHub
    tags = sorted({m["releaseTag"] for m in manifest})
    release_ids: Dict[str, int] = {}
    for tag in tags:
        rel = ensure_release(sess, gh_token, tag)
        rid = rel["id"]
        release_ids[tag] = rid
        existing = list_release_assets(sess, gh_token, rid)
        for name, dl_url in existing.items():
            if name.endswith(".mp4"):
                gid = name[:-4]
                if gid not in upload_state:
                    upload_state[gid] = {"tag": tag, "url": dl_url}
        print(f"[*] Релиз {tag} (id={rid}): уже залито {len(existing)} ассетов")

    UPLOAD_STATE_PATH.write_text(json.dumps(upload_state, indent=2, ensure_ascii=False), encoding="utf-8")

    todo = []
    for item in manifest:
        gid = item["id"]
        fpath = FILES_DIR / f"{gid}.mp4"
        if gid not in upload_state and fpath.exists() and fpath.stat().st_size > 2048:
            todo.append(item)

    print(f"[*] Фаза 3 (UPLOAD): всего={len(manifest)}, уже на GitHub={len(upload_state)}, к загрузке={len(todo)}")
    if not todo:
        print("[+] Все скачанные файлы уже загружены в GitHub Releases!")
        return

    lock = threading.Lock()
    stats = {"done": 0, "err": 0, "bytes": 0, "start": time.time()}
    pause_until = [0.0]
    thread_local = threading.local()

    def get_t_sess() -> requests.Session:
        if not hasattr(thread_local, "s"):
            s = requests.Session()
            if PROXY_URL:
                s.proxies.update(get_proxies())
            thread_local.s = s
        return thread_local.s

    def wait_if_paused():
        while True:
            with lock:
                rem_sleep = pause_until[0] - time.time()
            if rem_sleep <= 0:
                return
            time.sleep(min(rem_sleep, 5.0))

    def trigger_global_pause(seconds: float, reason: str):
        with lock:
            target = time.time() + seconds
            if target > pause_until[0] + 2:
                pause_until[0] = target
                print(f"[RATE LIMIT] Глобальная пауза {int(seconds)}с ({reason})")

    def upload_one(item: Dict[str, Any]):
        gid = item["id"]
        tag = item["releaseTag"]
        rid = release_ids[tag]
        fpath = FILES_DIR / f"{gid}.mp4"
        fname = f"{gid}.mp4"
        fsize = fpath.stat().st_size
        upload_url = f"https://uploads.github.com/repos/{STORAGE_FULL}/releases/{rid}/assets?name={fname}"
        headers = {
            **gh_api_headers(gh_token),
            "Content-Type": "video/mp4",
        }
        s = get_t_sess()

        net_attempts = 0
        rl_hits = 0
        while net_attempts < 6:
            wait_if_paused()
            try:
                with open(fpath, "rb") as fh:
                    r = s.post(upload_url, headers=headers, data=fh, timeout=(20, 180))

                # Проверяем основной rate limit
                rem = r.headers.get("X-RateLimit-Remaining")
                reset_ts = r.headers.get("X-RateLimit-Reset")
                if rem is not None and int(rem) < 50 and reset_ts:
                    sleep_s = max(15, int(reset_ts) - int(time.time()) + 10)
                    trigger_global_pause(min(sleep_s, 3700), f"core remaining={rem}")

                if r.status_code in (200, 201):
                    dl_url = r.json().get("browser_download_url") or (
                        f"https://github.com/{STORAGE_FULL}/releases/download/{tag}/{fname}"
                    )
                    with lock:
                        upload_state[gid] = {"tag": tag, "url": dl_url, "size": fsize}
                        stats["done"] += 1
                        stats["bytes"] += fsize
                        if stats["done"] % 25 == 0 or stats["done"] == len(todo):
                            UPLOAD_STATE_PATH.write_text(
                                json.dumps(upload_state, indent=2, ensure_ascii=False), encoding="utf-8"
                            )
                            elapsed = max(1.0, time.time() - stats["start"])
                            mb_s = (stats["bytes"] / 1024 / 1024) / elapsed
                            print(f"[UPLOAD] {len(upload_state)}/{len(manifest)} | +{stats['done']}/{len(todo)} | "
                                  f"{stats['bytes']/1024/1024/1024:.2f} GB | {mb_s:.2f} MB/s | err={stats['err']}")
                    return

                if r.status_code == 422 and "already_exists" in r.text:
                    dl_url = f"https://github.com/{STORAGE_FULL}/releases/download/{tag}/{fname}"
                    with lock:
                        upload_state[gid] = {"tag": tag, "url": dl_url, "size": fsize}
                        stats["done"] += 1
                    return

                if r.status_code in (403, 429):
                    rl_hits += 1
                    retry_after = r.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        wait_s = int(retry_after) + 5
                    elif rem is not None and int(rem) == 0 and reset_ts:
                        wait_s = max(30, int(reset_ts) - int(time.time()) + 10)
                    else:
                        # Вторичный rate limit GitHub (обычно 60-180с)
                        wait_s = min(300, 60 * rl_hits)
                    msg_snip = r.text.replace("\n", " ")[:120]
                    trigger_global_pause(wait_s, f"HTTP {r.status_code}: {msg_snip}")
                    continue

                if r.status_code in (408, 500, 502, 503, 504):
                    net_attempts += 1
                    wait = min(60, 5 * net_attempts)
                    print(f"[!] Upload retry {net_attempts}/6 for {fname}: HTTP {r.status_code} (sleep {wait}s)")
                    time.sleep(wait)
                    continue

                print(f"[-] Upload error {fname}: HTTP {r.status_code} {r.text[:200]}")
                break
            except Exception as e:
                net_attempts += 1
                wait = min(30, 4 * net_attempts)
                print(f"[!] Upload exception {net_attempts}/6 for {fname}: {e} (sleep {wait}s)")
                time.sleep(wait)

        with lock:
            stats["err"] += 1

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        list(ex.map(upload_one, todo))

    UPLOAD_STATE_PATH.write_text(json.dumps(upload_state, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[+] Фаза 3 завершена: загружено +{stats['done']}, всего на GitHub={len(upload_state)}, ошибок={stats['err']}")


def phase_update_catalog(push_github: bool = False):
    if not UPLOAD_STATE_PATH.exists():
        print("[-] upload_state.json не найден. Сначала выполните фазу upload.")
        sys.exit(1)

    upload_state: Dict[str, Dict[str, Any]] = json.loads(UPLOAD_STATE_PATH.read_text(encoding="utf-8"))
    existing_previews = {p.stem for p in (REPO_CLONE_DIR / "previews").glob("*.jpg")} if (REPO_CLONE_DIR / "previews").exists() else set()

    # Бэкап исходных каталогов перед заменой
    cat_backup = BACKUP_ROOT / "catalogs_before_migration"
    cat_backup.mkdir(parents=True, exist_ok=True)
    for cp in (MAIN_CATALOG, AD_CATALOG):
        if cp.exists():
            shutil.copy2(cp, cat_backup / cp.name)

    def patch_catalog(cat_path: Path, label: str):
        data = json.loads(cat_path.read_text(encoding="utf-8"))
        upd_vid = 0
        upd_icon = 0
        upd_prev = 0
        miss_vid = 0

        for g in data.get("games", []):
            for v in g.get("variants", []):
                gid = extract_gd_id(v.get("url", ""))
                if gid and gid in upload_state:
                    v["url"] = upload_state[gid]["url"]
                    upd_vid += 1
                    if gid in existing_previews:
                        v["previewUrl"] = f"https://raw.githubusercontent.com/{STORAGE_FULL}/main/previews/{gid}.jpg"
                        upd_prev += 1
                elif gid:
                    miss_vid += 1

                igid = extract_gd_id(v.get("iconUrl", ""))
                if igid and igid in upload_state:
                    v["iconUrl"] = upload_state[igid]["url"]
                    upd_icon += 1

        cat_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[+] {label}: заменено видео={upd_vid} (осталось на GDrive={miss_vid}), "
              f"иконок={upd_icon}, превью={upd_prev}")

    patch_catalog(MAIN_CATALOG, "MAIN")
    patch_catalog(AD_CATALOG, "AFTER_DARK")

    # Пересобираем .min.json.gz
    print("[*] Пересборка турбо-каталогов (.min.json.gz)...")
    subprocess.run([sys.executable, str(PROJECT_ROOT / "scripts" / "build_min_catalog.py")], check=True)

    # Выборочная HTTP-проверка 10 случайных ссылок
    sample_urls = [v["url"] for v in list(upload_state.values())[:10]]
    sess = requests.Session()
    if PROXY_URL:
        sess.proxies.update(get_proxies())
    ok_cnt = 0
    for u in sample_urls:
        try:
            r = sess.head(u, allow_redirects=True, timeout=15)
            if r.status_code == 200:
                ok_cnt += 1
        except Exception:
            pass
    print(f"[+] HTTP-проверка новых ссылок: {ok_cnt}/{len(sample_urls)} отвечают 200 OK")

    if push_github:
        gh_token, _ = GitHubPublisher.get_stored_credentials()
        repo_url = f"https://x-access-token:{gh_token}@github.com/Holy3holy-dev/H3H-Backgrounds.git"
        git_env = os.environ.copy()
        git_env["GIT_TERMINAL_PROMPT"] = "0"
        stage = [
            "catalog/data/catalog.json",
            "catalog/data/catalog_after_dark.json",
            "catalog/data/catalog.min.json",
            "catalog/data/catalog.min.json.gz",
            "catalog/data/catalog_after_dark.min.json",
            "catalog/data/catalog_after_dark.min.json.gz",
        ]
        subprocess.run(["git", "add"] + stage, cwd=str(PROJECT_ROOT), env=git_env, check=True)
        subprocess.run(
            ["git", "commit", "-m", "feat(storage): migrate media links from Google Drive to GitHub Releases"],
            cwd=str(PROJECT_ROOT), env=git_env, check=True
        )
        subprocess.run(["git", "push", repo_url, "HEAD:refs/heads/main"], cwd=str(PROJECT_ROOT), env=git_env, check=True)
        print("[+] Обновлённые каталоги успешно отправлены на GitHub main!")


def main():
    parser = argparse.ArgumentParser(description="H3H Migration: Google Drive -> GitHub Releases")
    parser.add_argument("--phase", choices=["download", "previews", "upload", "update-catalog", "all"], required=True)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--push", action="store_true", help="Автоматически запушить обновлённые каталоги на GitHub")
    args = parser.parse_args()

    if args.phase in ("download", "all"):
        phase_download(workers=args.workers)
    if args.phase in ("previews", "all"):
        phase_previews(workers=args.workers)
    if args.phase in ("upload", "all"):
        phase_upload(workers=min(args.workers, 4))
    if args.phase in ("update-catalog", "all"):
        phase_update_catalog(push_github=args.push)


if __name__ == "__main__":
    main()
