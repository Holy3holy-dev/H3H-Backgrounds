"""
H3H SteamGridDB -> HEVC (H.265) автоматический харвестер для 4IFIR / Latitude.

Реализует рекомендацию Cooler3D:
1. Находит игры Nintendo Switch из каталога и базы Title ID (switch_titles_db.json).
2. Парсит анимированные обложки со SteamGridDB (APNG и анимированный WebP/WebM):
   - Heroes (1920x620 / 3840x1240) и широкие Grids (920x430) -> видеофон 1280x720 30fps HEVC (hvc1)
   - Квадратные Grids (512x512 / 1024x1024) и портретные (600x900) -> видеоиконка 256x256 30fps HEVC (hvc1)
3. Загружает компактные HEVC MP4 и JPG-превью в Holy3holy-dev/H3H-Media-Storage.
4. Обновляет catalog/data/catalog.json, пересобирает catalog.min.json / catalog.min.json.gz / romfs
   и безопасно пушит изменения в ветку main (с предварительным fetch + merge).
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "studio"))

from h3h_studio.core.github_publisher import GitHubPublisher
from h3h_studio.core.github_storage import GitHubMediaStorage
from h3h_studio.core.steamgriddb import SteamGridDBClient

CATALOG_PATH = PROJECT_ROOT / "catalog" / "data" / "catalog.json"
MIN_CATALOG_PATH = PROJECT_ROOT / "catalog" / "data" / "catalog.min.json"
GZ_CATALOG_PATH = PROJECT_ROOT / "catalog" / "data" / "catalog.min.json.gz"
ROMFS_CATALOG_PATH = PROJECT_ROOT / "downloader" / "romfs" / "catalog.json"
SWITCH_DB_PATH = PROJECT_ROOT / "studio" / "h3h_studio" / "data" / "switch_titles_db.json"
LOG_PATH = PROJECT_ROOT / "catalog" / "data" / "steamgriddb_hevc_log.json"

STAGE_DIR = Path(r"H:\h3h_stage\sgdb_hevc") if Path(r"H:\h3h_stage").parent.exists() else (PROJECT_ROOT / "tmp" / "sgdb_hevc_stage")
STAGE_DIR.mkdir(parents=True, exist_ok=True)

# Приоритетные хиты Nintendo Switch и популярные ПК-порты на Switch
# (матчатся по реальным Title ID из catalog.json и switch_titles_db.json)
PRIORITY_HIT_KEYWORDS = [
    "The Legend of Zelda: Breath of the Wild",
    "The Legend of Zelda: Tears of the Kingdom",
    "The Legend of Zelda: Echoes of Wisdom",
    "The Legend of Zelda: Link's Awakening",
    "The Legend of Zelda: Skyward Sword",
    "Super Mario Odyssey",
    "Super Mario Bros. Wonder",
    "Mario Kart 8 Deluxe",
    "Super Smash Bros. Ultimate",
    "Super Mario 3D World",
    "Paper Mario: The Thousand-Year Door",
    "Super Mario RPG",
    "Luigi's Mansion 3",
    "Metroid Dread",
    "Metroid Prime Remastered",
    "Hollow Knight",
    "Hades",
    "Animal Crossing: New Horizons",
    "Splatoon 3",
    "Pikmin 4",
    "Kirby and the Forgotten Land",
    "Donkey Kong Country: Tropical Freeze",
    "Persona 5 Royal",
    "Persona 4 Golden",
    "Persona 3 Portable",
    "Xenoblade Chronicles 3",
    "Xenoblade Chronicles 2",
    "Xenoblade Chronicles: Definitive Edition",
    "Fire Emblem: Three Houses",
    "Fire Emblem Engage",
    "Astral Chain",
    "Bayonetta 3",
    "Bayonetta 2",
    "Pokemon Legends: Arceus",
    "Pokemon Scarlet",
    "Pokemon Violet",
    "Pokemon Sword",
    "Monster Hunter Rise",
    "The Witcher 3",
    "Red Dead Redemption",
    "The Elder Scrolls V: Skyrim",
    "NieR:Automata",
    "Dark Souls: Remastered",
    "DOOM Eternal",
    "DOOM",
    "Cuphead",
    "Celeste",
    "Ori and the Will of the Wisps",
    "Ori and the Blind Forest",
    "Dead Cells",
    "Stardew Valley",
    "Balatro",
    "Dave the Diver",
    "Cult of the Lamb",
    "Blasphemous",
    "Blasphemous 2",
    "Sea of Stars",
    "Prince of Persia: The Lost Crown",
    "Katana ZERO",
    "Inscryption",
    "Dredge",
    "Outer Wilds",
    "Tunic",
    "Signalis",
    "Undertale",
    "Subnautica",
    "No Man's Sky",
    "Alien: Isolation",
    "BioShock Remastered",
    "BioShock Infinite",
    "Borderlands 2",
    "Metro 2033 Redux",
    "Metro: Last Light Redux",
    "Diablo III",
    "Diablo II: Resurrected",
    "Portal",
    "Minecraft",
    "Terraria",
    "Sonic Frontiers",
    "Sonic Mania",
    "Dragon Quest XI",
    "Octopath Traveler II",
    "Octopath Traveler",
    "Shin Megami Tensei V",
    "Final Fantasy VII",
    "Crisis Core",
    "Resident Evil 4",
    "Dying Light",
    "Hogwarts Legacy",
    "It Takes Two",
    "Little Nightmares",
    "Little Nightmares II",
    "Disco Elysium",
    "Slay the Spire",
    "Vampire Survivors",
    "Shovel Knight",
    "Risk of Rain 2",
    "Enter the Gungeon",
    "Hotline Miami",
    "Inside",
    "Limbo",
    "Gris",
    "Spiritfarer",
    "A Short Hike",
]


def clean_game_title(raw_title: str) -> str:
    """Очищает название игры от релизных тегов [NSP], [RUS], версий и спецсимволов."""
    s = raw_title or ""
    # Убираем квадратные и короткие скобочные теги репаков/аббревиатур типа (P3P), (RUS)
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(r"\((?:RUS|ENG|Multi\d*|RePack|порт|Mod\.|Switch|Nintendo Switch|20\d\d|19\d\d|[A-Z0-9]{2,5})[^)]*\)", " ", s, flags=re.I)
    # Если после двоеточия или слеша идёт русский дубликат в скобках — убираем его
    s = re.sub(r"\([^)]*[А-Яа-яЁё][^)]*\)", " ", s)
    s = s.replace("™", "").replace("®", "").replace("©", "")
    # Убираем суффиксы изданий, мешающие поиску в SteamGridDB
    s = re.sub(r"\b(?:Nintendo Switch Edition|Switch Edition|Complete Edition|Definitive Edition|Deluxe Edition|Gold Edition|GOTY|Game of the Year Edition|Cloud Version)\b", " ", s, flags=re.I)
    s = re.sub(r"\s+", " ", s).strip(" -:|/")
    return s


def norm_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def match_sgdb_game(client: SteamGridDBClient, clean_title: str) -> Optional[Dict[str, Any]]:
    """Ищет наиболее точно совпадающую игру в SteamGridDB."""
    if not clean_title or len(clean_title) < 2:
        return None
    results = client.search_game(clean_title)
    if not results:
        # Если в названии есть двоеточие, пробуем базовую часть до двоеточия (если она >= 5 символов)
        if ":" in clean_title:
            short = clean_title.split(":", 1)[0].strip()
            if len(short) >= 5:
                results = client.search_game(short)
    if not results:
        return None

    target_norm = norm_key(clean_title)
    best_item = None
    best_score = 0.0

    for item in results[:10]:
        cand_name = item.get("name", "")
        cand_norm = norm_key(cand_name)
        if not cand_norm:
            continue
        if cand_norm == target_norm:
            return item
        ratio = SequenceMatcher(None, target_norm, cand_norm).ratio()
        # Бонус, если все слова целевого имени входят в результат (или наоборот)
        t_words = set(target_norm.split())
        c_words = set(cand_norm.split())
        if t_words and c_words:
            overlap = len(t_words & c_words) / max(len(t_words), len(c_words))
            ratio = max(ratio, overlap * 0.95)
        if ratio > best_score:
            best_score = ratio
            best_item = item

    if best_item and best_score >= 0.72:
        return best_item
    return None


def atomic_write_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def load_log() -> Dict[str, Any]:
    if LOG_PATH.exists():
        try:
            return json.loads(LOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "processed_title_ids": [],
        "no_animated_title_ids": [],
        "uploaded_asset_urls": [],
        "stats": {
            "hevc_backgrounds_added": 0,
            "hevc_icons_added": 0,
            "raw_bytes_total": 0,
            "hevc_bytes_total": 0,
            "games_enriched": 0,
        },
        "updatedAt": "",
    }


def save_log(log_data: Dict[str, Any]) -> None:
    log_data["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    atomic_write_json(LOG_PATH, log_data)


def rebuild_min_catalog() -> None:
    """Пересобирает catalog.min.json, catalog.min.json.gz и romfs/catalog.json."""
    script = PROJECT_ROOT / "scripts" / "build_min_catalog.py"
    if script.exists():
        subprocess.run([sys.executable, str(script)], cwd=str(PROJECT_ROOT), check=True)


def safe_git_push(added_bg: int, added_icons: int) -> bool:
    """Безопасно коммитит и пушит обновлённый каталог в origin/main с предварительным merge."""
    tok, _ = GitHubPublisher.get_stored_credentials()
    if not tok:
        print("[!] GitHub токен не найден — пропускаю git push.")
        return False
    auth_url = f"https://x-access-token:{tok.strip()}@github.com/Holy3holy-dev/H3H-Backgrounds.git"
    files_to_commit = [
        "catalog/data/catalog.json",
        "catalog/data/catalog.min.json",
        "catalog/data/catalog.min.json.gz",
        "catalog/data/steamgriddb_hevc_log.json",
        "downloader/romfs/catalog.json",
    ]
    try:
        subprocess.run(["git", "add", "--"] + files_to_commit, cwd=str(PROJECT_ROOT), check=True)
        diff = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=str(PROJECT_ROOT), capture_output=True, text=True, check=True,
        )
        if not diff.stdout.strip():
            print("[*] Нет изменений для коммита.")
            return True
        msg = f"feat(catalog): +{added_bg} HEVC фонов и +{added_icons} HEVC иконок со SteamGridDB"
        subprocess.run(["git", "commit", "-m", msg], cwd=str(PROJECT_ROOT), check=True)
        subprocess.run(["git", "fetch", auth_url, "main"], cwd=str(PROJECT_ROOT), check=True, capture_output=True)
        subprocess.run(["git", "merge", "FETCH_HEAD", "--no-edit"], cwd=str(PROJECT_ROOT), check=True)
        subprocess.run(["git", "push", auth_url, "HEAD:main"], cwd=str(PROJECT_ROOT), check=True, capture_output=True)
        print(f"[OK] Каталог отправлен в GitHub main ({msg})")
        return True
    except Exception as e:
        print(f"[!] Ошибка git push: {e}")
        return False


def build_candidate_queue(
    catalog: Dict[str, Any],
    processed_ids: Set[str],
    no_anim_ids: Set[str],
    only_missing_hevc: bool = True,
) -> List[Tuple[str, str, str]]:
    """
    Формирует приоритетную очередь (titleId, displayTitle, searchTitle):
    1. Популярные хиты Switch (из catalog.json + switch_titles_db.json) без HEVC.
    2. Остальные игры из catalog.json без HEVC (сначала с наибольшим числом вариантов).
    3. Новые Switch-игры из switch_titles_db.json, которых ещё нет в каталоге.
    """
    cat_games = catalog.get("games", [])
    cat_by_tid: Dict[str, Dict[str, Any]] = {}
    for g in cat_games:
        tid = str(g.get("titleId", "")).strip().upper()
        if len(tid) == 16:
            cat_by_tid[tid] = g

    def has_hevc(g: Optional[Dict[str, Any]]) -> bool:
        if not g:
            return False
        return any(str(v.get("codec", "")).lower() == "hevc" for v in g.get("variants", []))

    # Загружаем базу всех официальных Switch Title ID
    db_by_tid: Dict[str, str] = {}
    if SWITCH_DB_PATH.exists():
        try:
            db_items = json.loads(SWITCH_DB_PATH.read_text(encoding="utf-8"))
            for item in db_items:
                tid = str(item.get("titleId", "")).strip().upper()
                title = str(item.get("title", "")).strip()
                if len(tid) == 16 and tid.startswith("0100") and title and not item.get("isHomebrew"):
                    db_by_tid.setdefault(tid, clean_game_title(title))
        except Exception as e:
            print(f"[!] Ошибка чтения switch_titles_db.json: {e}")

    # Объединённый словарь всех известных Switch-игр
    all_titles: Dict[str, Tuple[str, str]] = {}
    for tid, g in cat_by_tid.items():
        if tid == "0000000000000000":
            continue
        raw = str(g.get("title", "")).strip()
        clean = clean_game_title(raw)
        if clean:
            all_titles[tid] = (raw, clean)
    for tid, clean in db_by_tid.items():
        if tid not in all_titles and clean:
            all_titles[tid] = (clean, clean)

    queue: List[Tuple[str, str, str]] = []
    queued: Set[str] = set()

    def try_add(tid: str, disp: str, search: str) -> None:
        if tid in queued or tid in processed_ids or tid in no_anim_ids:
            return
        if only_missing_hevc and has_hevc(cat_by_tid.get(tid)):
            return
        if not search or len(search) < 2:
            return
        # Пропускаем чисто японские/китайские названия без латиницы (SteamGridDB лучше ищет по латинице)
        if not re.search(r"[A-Za-z]", search):
            return
        queued.add(tid)
        queue.append((tid, disp, search))

    # --- Приоритет 1: Топовые хиты Switch ---
    norm_lookup: List[Tuple[str, str, str, str]] = [
        (tid, disp, search, norm_key(search))
        for tid, (disp, search) in all_titles.items()
    ]
    for kw in PRIORITY_HIT_KEYWORDS:
        kw_norm = norm_key(kw)
        best_match = None
        best_r = 0.0
        for tid, disp, search, sn in norm_lookup:
            if tid in queued or tid in processed_ids or tid in no_anim_ids:
                continue
            if sn == kw_norm:
                best_match = (tid, disp, search)
                best_r = 1.0
                break
            if kw_norm in sn:
                # Предпочитаем самое короткое (оригинальное) совпадение, не DLC/Demo
                if any(bad in sn for bad in ("demo", "trial", "soundtrack", "dlc", "bundle")):
                    continue
                r = len(kw_norm) / max(1, len(sn))
                if r > best_r:
                    best_r = r
                    best_match = (tid, disp, search)
        if best_match and best_r >= 0.65:
            try_add(*best_match)

    # --- Приоритет 2: Существующие игры каталога (сначала более популярные по числу вариантов) ---
    sorted_cat = sorted(
        cat_games,
        key=lambda g: len(g.get("variants", [])),
        reverse=True,
    )
    for g in sorted_cat:
        tid = str(g.get("titleId", "")).strip().upper()
        if len(tid) != 16 or tid == "0000000000000000":
            continue
        disp = str(g.get("title", "")).strip()
        try_add(tid, disp, clean_game_title(disp))

    # --- Приоритет 3: Новые официальные Switch-игры из switch_titles_db.json ---
    for tid, clean in db_by_tid.items():
        if tid not in cat_by_tid:
            try_add(tid, clean, clean)

    return queue


def run_batch(args: argparse.Namespace) -> Tuple[int, int]:
    """Выполняет один батч пополнения HEVC-фонами и иконками со SteamGridDB."""
    if not CATALOG_PATH.exists():
        raise FileNotFoundError(f"Каталог не найден: {CATALOG_PATH}")

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    games_list: List[Dict[str, Any]] = catalog.get("games", [])
    games_map: Dict[str, Dict[str, Any]] = {
        str(g.get("titleId", "")).strip().upper(): g for g in games_list
    }

    log_data = load_log()
    processed_ids: Set[str] = set(log_data.get("processed_title_ids", []))
    no_anim_ids: Set[str] = set(log_data.get("no_animated_title_ids", []))
    uploaded_urls: Set[str] = set(log_data.get("uploaded_asset_urls", []))

    queue = build_candidate_queue(
        catalog=catalog,
        processed_ids=processed_ids,
        no_anim_ids=no_anim_ids,
        only_missing_hevc=args.only_missing_hevc,
    )
    print(f"[*] Очередь SteamGridDB HEVC: {len(queue)} кандидатов (лимит батча: {args.limit} новых HEVC-фонов)")

    client = SteamGridDBClient()
    added_bg = 0
    added_icons = 0
    checked_games = 0
    max_checks = max(args.limit * 4, 40)

    for tid, disp_title, search_title in queue:
        if added_bg >= args.limit or checked_games >= max_checks:
            break
        checked_games += 1
        print(f"\n[{checked_games}] {disp_title} ({tid}) -> поиск '{search_title}'...")

        sgdb_game = match_sgdb_game(client, search_title)
        if not sgdb_game:
            print("  [-] Не найдено точного совпадения в SteamGridDB.")
            no_anim_ids.add(tid)
            log_data["no_animated_title_ids"] = sorted(no_anim_ids)
            save_log(log_data)
            continue

        sgdb_id = int(sgdb_game["id"])
        sgdb_name = sgdb_game.get("name", search_title)
        print(f"  [+] SteamGridDB match: {sgdb_name} (id={sgdb_id})")

        # 1. Ищем анимированные Heroes + Wide Grids (только широкоформатные 16:9-совместимые!)
        heroes = client.get_animated_heroes(sgdb_id)
        wide_grids = client.get_animated_wide_grids(sgdb_id)

        bg_candidates: List[Tuple[int, int, str, Dict[str, Any]]] = []
        for h in heroes:
            u = h.get("url", "")
            if u and u not in uploaded_urls:
                bg_candidates.append((2, int(h.get("score") or 0), "Hero", h))
        for wg in wide_grids:
            u = wg.get("url", "")
            if u and u not in uploaded_urls:
                bg_candidates.append((1, int(wg.get("score") or 0), "WideGrid", wg))

        # Сортируем: сначала Heroes, затем по рейтингу сообщества и ширине
        bg_candidates.sort(key=lambda x: (x[0], x[1], int(x[3].get("width") or 0)), reverse=True)

        # 2. Если нужны иконки и у игры их ещё нет — ищем Square / Portrait animated grids
        existing_game = games_map.get(tid)
        game_has_icon = bool(
            existing_game and any(v.get("iconUrl") for v in existing_game.get("variants", []))
        )
        icon_uploaded_info: Optional[Dict[str, Any]] = None

        if args.with_icons and not game_has_icon:
            sq_grids = client.get_animated_square_grids(sgdb_id)
            icon_pool: List[Tuple[int, int, bool, Dict[str, Any]]] = []
            for g_item in sq_grids:
                u = g_item.get("url", "")
                if u and u not in uploaded_urls:
                    icon_pool.append((2, int(g_item.get("score") or 0), False, g_item))
            if not icon_pool:
                port_grids = client.get_animated_portrait_grids(sgdb_id)
                for g_item in port_grids:
                    u = g_item.get("url", "")
                    if u and u not in uploaded_urls:
                        icon_pool.append((1, int(g_item.get("score") or 0), True, g_item))
            icon_pool.sort(key=lambda x: (x[0], x[1]), reverse=True)

            for _, _, is_port, ic_item in icon_pool[:2]:
                ic_url = ic_item["url"]
                ic_hash = hashlib.md5(ic_url.encode()).hexdigest()[:8]
                ic_mp4 = STAGE_DIR / f"icon_{tid}_{ic_hash}.mp4"
                print(f"  -> Конвертация видеоиконки 256x256 HEVC ({'Portrait' if is_port else 'Square'})...")
                ic_info = client.download_and_convert_icon_hevc(ic_url, ic_mp4, is_portrait=is_port, crf=21)
                if not ic_info:
                    continue
                raw_kb = ic_info.get("raw_bytes", 0) // 1024
                out_kb = ic_info.get("size_bytes", 0) // 1024
                print(f"     [HEVC Icon] {raw_kb} КБ -> {out_kb} КБ ({ic_info.get('duration', 0)}с)")
                if args.dry_run:
                    icon_uploaded_info = {
                        "url": f"dry-run://icon/{ic_hash}",
                        "sizeBytes": ic_info["size_bytes"],
                        "sourceUrl": ic_url,
                    }
                    ic_mp4.unlink(missing_ok=True)
                    break
                try:
                    up_ic = GitHubMediaStorage.upload_file(ic_mp4, bucket="icons", generate_preview=False)
                    if up_ic and up_ic.get("directUrl"):
                        icon_uploaded_info = {
                            "url": up_ic["directUrl"],
                            "sizeBytes": ic_info["size_bytes"],
                            "sourceUrl": ic_url,
                        }
                        uploaded_urls.add(ic_url)
                        added_icons += 1
                        log_data["stats"]["hevc_icons_added"] += 1
                        log_data["stats"]["raw_bytes_total"] += ic_info.get("raw_bytes", 0)
                        log_data["stats"]["hevc_bytes_total"] += ic_info.get("size_bytes", 0)
                        break
                except Exception as e:
                    print(f"  [!] Ошибка загрузки иконки в GitHub Storage: {e}")
                finally:
                    ic_mp4.unlink(missing_ok=True)

        if not bg_candidates and not icon_uploaded_info:
            print("  [-] Анимированных обложек (APNG/WebP) нет.")
            no_anim_ids.add(tid)
            log_data["no_animated_title_ids"] = sorted(no_anim_ids)
            save_log(log_data)
            continue

        # 3. Конвертируем и загружаем до max_per_game видеофонов HEVC 1280x720
        game_added_here = 0
        for _, score, kind_lbl, bg_item in bg_candidates:
            if game_added_here >= args.max_per_game or added_bg >= args.limit:
                break
            art_url = bg_item["url"]
            var_id = "sgdb_" + hashlib.md5(art_url.encode()).hexdigest()[:10]
            out_mp4 = STAGE_DIR / f"{var_id}.mp4"

            author_name = (bg_item.get("author") or {}).get("name") or "SteamGridDB"
            print(f"  -> Конвертация {kind_lbl} ({bg_item.get('width')}x{bg_item.get('height')}, score={score}) в 720p HEVC...")
            info = client.download_and_convert_hevc(art_url, out_mp4, max_duration_sec=20.0, codec="hevc", crf=21)
            if not info:
                continue

            raw_kb = info.get("raw_bytes", 0) // 1024
            out_kb = info.get("size_bytes", 0) // 1024
            ratio_x = round(info.get("raw_bytes", 1) / max(1, info.get("size_bytes", 1)), 1)
            print(f"     [HEVC 720p] {raw_kb} КБ -> {out_kb} КБ (сжатие {ratio_x}x, {info.get('duration', 0)}с)")

            if args.dry_run:
                out_mp4.unlink(missing_ok=True)
                game_added_here += 1
                added_bg += 1
                continue

            try:
                up_res = GitHubMediaStorage.upload_file(out_mp4, bucket="main", generate_preview=True)
                direct_url = up_res.get("directUrl", "")
                preview_url = up_res.get("previewUrl", "")
                if not direct_url:
                    print("  [!] Пустой directUrl от GitHubMediaStorage.")
                    continue
            except Exception as e:
                print(f"  [!] Ошибка загрузки фона в GitHub Storage: {e}")
                continue
            finally:
                out_mp4.unlink(missing_ok=True)

            # Регистрируем в каталоге
            if tid not in games_map:
                new_game = {
                    "titleId": tid,
                    "title": disp_title,
                    "publisher": "Nintendo Switch",
                    "variants": [],
                }
                games_list.append(new_game)
                games_map[tid] = new_game

            g_entry = games_map[tid]
            var_num = len(g_entry["variants"]) + 1
            var_label = f"SteamGridDB {kind_lbl} #{var_num}"
            variant_entry: Dict[str, Any] = {
                "id": var_id,
                "name": var_label,
                "style": "SteamGridDB HEVC",
                "version": "1.0",
                "url": direct_url,
                "previewUrl": preview_url,
                "sizeBytes": info["size_bytes"],
                "sha256": info["sha256"],
                "durationSec": info["duration"],
                "author": f"SGDB/{author_name}",
                "codec": "hevc",
                "width": 1280,
                "height": 720,
                "fps": 30.0,
                "hasAudio": False,
                "notes": f"Latitude HEVC (hvc1) из SteamGridDB {kind_lbl} ({raw_kb}КБ -> {out_kb}КБ)",
            }
            if icon_uploaded_info and game_added_here == 0:
                variant_entry["hasIcon"] = True
                variant_entry["iconUrl"] = icon_uploaded_info["url"]
                variant_entry["iconSizeBytes"] = icon_uploaded_info["sizeBytes"]
                variant_entry["iconCodec"] = "hevc"
                variant_entry["iconWidth"] = 256
                variant_entry["iconHeight"] = 256
                icon_uploaded_info = None  # уже привязали

            # Ставим новый компактный HEVC-вариант в начало или добавляем в конец — добавим в начало,
            # чтобы на Switch по умолчанию выбирался самый лёгкий и плавный HEVC-фон!
            g_entry["variants"].insert(0, variant_entry)

            uploaded_urls.add(art_url)
            game_added_here += 1
            added_bg += 1
            log_data["stats"]["hevc_backgrounds_added"] += 1
            log_data["stats"]["raw_bytes_total"] += info.get("raw_bytes", 0)
            log_data["stats"]["hevc_bytes_total"] += info.get("size_bytes", 0)

        # Если фонов не нашлось, но видеоиконка загрузилась — привязываем к первому варианту игры
        if icon_uploaded_info and tid in games_map and games_map[tid].get("variants"):
            v0 = games_map[tid]["variants"][0]
            if not v0.get("iconUrl"):
                v0["hasIcon"] = True
                v0["iconUrl"] = icon_uploaded_info["url"]
                v0["iconSizeBytes"] = icon_uploaded_info["sizeBytes"]
                v0["iconCodec"] = "hevc"
                v0["iconWidth"] = 256
                v0["iconHeight"] = 256

        if game_added_here > 0 or added_icons > 0:
            processed_ids.add(tid)
            if game_added_here > 0:
                log_data["stats"]["games_enriched"] += 1
            if not args.dry_run:
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                catalog["updatedAt"] = now_iso
                catalog["lastUpdated"] = now_iso
                catalog["totalGames"] = len(games_list)
                catalog["totalVariants"] = sum(len(g.get("variants", [])) for g in games_list)
                atomic_write_json(CATALOG_PATH, catalog)
                log_data["processed_title_ids"] = sorted(processed_ids)
                log_data["uploaded_asset_urls"] = sorted(uploaded_urls)
                save_log(log_data)
        else:
            no_anim_ids.add(tid)
            log_data["no_animated_title_ids"] = sorted(no_anim_ids)
            save_log(log_data)

        # Мягкая пауза, чтобы уважать rate-limit SteamGridDB API
        time.sleep(0.4)

    print("\n" + "=" * 60)
    print(f"[ИТОГ БАТЧА] Добавлено HEVC-фонов: {added_bg} | HEVC-иконок: {added_icons} | Проверено игр: {checked_games}")
    st = log_data["stats"]
    if st["hevc_bytes_total"] > 0:
        raw_mb = st["raw_bytes_total"] / (1024 * 1024)
        hevc_mb = st["hevc_bytes_total"] / (1024 * 1024)
        print(f"[ЭКОНОМИЯ HEVC] Исходники APNG/WebP: {raw_mb:.1f} МБ -> HEVC: {hevc_mb:.1f} МБ ({raw_mb / max(0.01, hevc_mb):.1f}x компактнее)")
    print("=" * 60)

    if not args.dry_run and (added_bg > 0 or added_icons > 0):
        print("[*] Пересборка catalog.min.json и catalog.min.json.gz...")
        rebuild_min_catalog()
        if not args.no_push:
            safe_git_push(added_bg, added_icons)

    return added_bg, added_icons


def main() -> None:
    parser = argparse.ArgumentParser(description="SteamGridDB APNG/WebP -> HEVC Harvester для 4IFIR/Latitude")
    parser.add_argument("--limit", type=int, default=20, help="Сколько новых HEVC-фонов добавить за один батч")
    parser.add_argument("--max-per-game", type=int, default=2, help="Максимум HEVC-фонов на одну игру")
    parser.add_argument("--with-icons", action="store_true", help="Также парсить анимированные Square/Portrait обложки как 256x256 HEVC иконки")
    parser.add_argument("--all-games", action="store_true", help="Не пропускать игры, у которых уже есть HEVC-варианты")
    parser.add_argument("--no-push", action="store_true", help="Не делать git commit/push после батча")
    parser.add_argument("--dry-run", action="store_true", help="Тестовый прогон без загрузки на GitHub и изменения каталога")
    parser.add_argument("--continuous", action="store_true", help="Непрерывный фоновый режим пополнения библиотеки")
    parser.add_argument("--interval", type=int, default=30, help="Пауза (сек) между батчами в непрерывном режиме")
    args = parser.parse_args()
    args.only_missing_hevc = not args.all_games

    if args.continuous:
        print(f"[*] Запуск непрерывного SteamGridDB HEVC-харвестера (батч={args.limit}, интервал={args.interval}с, icons={args.with_icons})")
        cycle = 0
        while True:
            cycle += 1
            print(f"\n>>> ЦИКЛ #{cycle} ({datetime.now().strftime('%H:%M:%S')}) <<<")
            try:
                bg, ic = run_batch(args)
                if bg == 0 and ic == 0:
                    print("[*] В этом цикле новых ассетов не найдено, пауза 180с...")
                    time.sleep(180)
                    continue
            except Exception as e:
                print(f"[!] Ошибка в цикле #{cycle}: {e}")
                time.sleep(60)
                continue
            time.sleep(max(5, args.interval))
    else:
        run_batch(args)


if __name__ == "__main__":
    main()
