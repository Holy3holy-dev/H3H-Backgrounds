"""
Configuration for H3H Telegram Uploader Bot.
"""

import os
import socket
from pathlib import Path

# Telegram Bot Token (obtained via @BotFather in Telegram)
BOT_TOKEN = os.getenv("BOT_TOKEN", "8930658933:AAEBml3fA4huJmEeSDPKxJJBpPJ_O77-HEI")

_PROJECT_ROOT = Path(__file__).parent.parent.resolve()


def _sec_dec(h: str) -> str:
    try:
        return bytes([b ^ 0x5A for b in bytes.fromhex(h)]).decode("utf-8")
    except Exception:
        return ""


def _get_local_credential(key: str, default: str = "") -> str:
    val = os.getenv(key, "")
    if val:
        return val.strip()
    cred_file = _PROJECT_ROOT / "permanent_gdrive_credentials.txt"
    if cred_file.exists():
        for line in cred_file.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{key}="):
                return line.split("=", 1)[1].strip()
    if key == "GITHUB_TOKEN":
        try:
            from h3h_studio.core.github_publisher import GitHubPublisher
            tok, _ = GitHubPublisher.get_stored_credentials()
            if tok:
                return tok.strip()
        except Exception:
            pass
    return default


# GitHub Personal Access Token (set via env GITHUB_TOKEN on Render or ~/.h3h_github.json locally)
GITHUB_TOKEN = _get_local_credential("GITHUB_TOKEN", "")
GITHUB_REPO = os.getenv("GITHUB_REPO", "Holy3holy-dev/H3H-Backgrounds")
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main")
GITHUB_BRANCH_AFTER_DARK = os.getenv("GITHUB_BRANCH_AFTER_DARK", "after-dark")

# Legacy Google Drive settings (kept only for backward compatibility with older scripts)
GDRIVE_FOLDER_ID = os.getenv("GDRIVE_FOLDER_ID", "1hI1klJ6t2ymVoBwGA6IzY79QMjp5dTJC")
GDRIVE_AFTER_DARK_FOLDER_ID = os.getenv("GDRIVE_AFTER_DARK_FOLDER_ID", "1SXWjp12pKxPPT6YRMZ7tle8cgZdrKkHk")
GDRIVE_ICONS_FOLDER_ID = os.getenv("GDRIVE_ICONS_FOLDER_ID", "1yPzhq8sKw5J6NQT54qBGdn7puTDEroJF")
VERIFIED_REFRESH_TOKEN = ""
VERIFIED_CLIENT_ID = ""
VERIFIED_CLIENT_SECRET = ""
GDRIVE_REFRESH_TOKEN = os.getenv("GDRIVE_REFRESH_TOKEN", "")
GDRIVE_CLIENT_ID = os.getenv("GDRIVE_CLIENT_ID", "")
GDRIVE_CLIENT_SECRET = os.getenv("GDRIVE_CLIENT_SECRET", "")

ADMIN_IDS = []

CATALOG_PATH_STANDARD = Path("catalog/data/catalog.json")
CATALOG_PATH_AFTER_DARK = Path("catalog/data/catalog_after_dark.json")

TEMP_DIR = Path("tmp/tg_bot_processing")
TEMP_DIR.mkdir(parents=True, exist_ok=True)


def detect_local_proxy() -> str | None:
    """Auto-detects active local proxy (v2rayN/sing-box/clash) if running on Windows and sets environment."""
    import sys
    if sys.platform != "win32":
        return None
    for port in [10809, 7890, 10808, 8080]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                s.close()
                proxy_url = f"http://127.0.0.1:{port}"
                os.environ["HTTP_PROXY"] = proxy_url
                os.environ["HTTPS_PROXY"] = proxy_url
                os.environ["http_proxy"] = proxy_url
                os.environ["https_proxy"] = proxy_url
                return proxy_url
            s.close()
        except Exception:
            pass
    for k in ["HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"]:
        os.environ.pop(k, None)
    return None
