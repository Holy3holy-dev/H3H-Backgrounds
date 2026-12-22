"""
H3H Deep SteamGridDB -> HEVC (H.265) многофазный мастер-харвестер для 4IFIR / Latitude.

Фаза 1 (DEEP ENRICH):
  Проходит все ~365+ игр (Switch + порты), у которых на SteamGridDB уже подтверждены
  анимированные обложки, и добирает ВСЕ оставшиеся уникальные варианты:
  - до 12 компактных HEVC-видеофонов (1280x720 30fps hvc1) из Heroes + Wide Grids;
  - до 5 уникальных HEVC-видеоиконок (256x256 30fps hvc1) из Square + Portrait Grids.

Фаза 2 (EXPANDED PORTS & CLASSICS):
  Проходит ~220+ дополнительных культовых игр PS Vita (0A01), PSP (0A02),
  Xbox 360 (0A03) и ретро/ПК-портов (0A04 — PS2, GameCube, Wii, N64, Dreamcast, 3DS, PC)
  с авто-дедупликацией против Switch-каталога и тем же глубоким добором всех вариантов.

Автоматически пересобирает catalog.min.json / .gz / romfs и пушит в GitHub main
после каждых --push-every новых ассетов. Состояние сохраняется после каждой игры.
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
from scripts.harvest_steamgriddb_hevc import (
    CATALOG_PATH,
    LOG_PATH as SWITCH_LOG_PATH,
    PRIORITY_HIT_KEYWORDS,
    STAGE_DIR,
    atomic_write_json,
    clean_game_title,
    rebuild_min_catalog,
)
from scripts.harvest_ports_hevc import (
    PLATFORM_PREFIX,
    PORTS_LOG_PATH,
    extract_numbers,
    norm_title,
    strict_match_sgdb,
)

DEEP_LOG_PATH = PROJECT_ROOT / "catalog" / "data" / "deep_sgdb_hevc_log.json"

# Расширенный кураторский список портов и культовых игр для авто-матчинга v1.8.0+
EXPANDED_PORTS: List[Tuple[str, str]] = [
    # --- PS Vita (0A01) ---
    ("PS Vita", "Persona 4: Dancing All Night"),
    ("PS Vita", "Zero Escape: Virtue's Last Reward"),
    ("PS Vita", "Danganronpa: Trigger Happy Havoc"),
    ("PS Vita", "Danganronpa 2: Goodbye Despair"),
    ("PS Vita", "Danganronpa V3: Killing Harmony"),
    ("PS Vita", "Ys: Memories of Celceta"),
    ("PS Vita", "The Legend of Heroes: Trails of Cold Steel"),
    ("PS Vita", "The Legend of Heroes: Trails of Cold Steel II"),
    ("PS Vita", "God Eater 2: Rage Burst"),
    ("PS Vita", "God Eater Resurrection"),
    ("PS Vita", "Tales of Hearts R"),
    ("PS Vita", "Steins;Gate"),
    ("PS Vita", "Velocity 2X"),
    ("PS Vita", "Helldivers"),
    ("PS Vita", "Digimon Story: Cyber Sleuth"),
    ("PS Vita", "World of Final Fantasy"),
    ("PS Vita", "Salt and Sanctuary"),
    ("PS Vita", "Nuclear Throne"),
    ("PS Vita", "Lumines: Electronic Symphony"),
    ("PS Vita", "Rayman Origins"),
    ("PS Vita", "Rayman Legends"),
    ("PS Vita", "Hotline Miami 2: Wrong Number"),
    ("PS Vita", "Spelunky"),
    ("PS Vita", "Guacamelee!"),
    ("PS Vita", "Darkest Dungeon"),
    ("PS Vita", "Shovel Knight"),
    ("PS Vita", "Fez"),
    ("PS Vita", "Super Meat Boy"),
    ("PS Vita", "TxK"),
    ("PS Vita", "Resogun"),

    # --- PSP (0A02) ---
    ("PSP", "Persona 2: Innocent Sin"),
    ("PSP", "Shin Megami Tensei: Persona"),
    ("PSP", "Final Fantasy IV: The Complete Collection"),
    ("PSP", "Final Fantasy Type-0"),
    ("PSP", "Tactics Ogre: Let Us Cling Together"),
    ("PSP", "Valkyrie Profile: Lenneth"),
    ("PSP", "Ys Seven"),
    ("PSP", "Ys: The Oath in Felghana"),
    ("PSP", "Star Ocean: First Departure"),
    ("PSP", "Monster Hunter Freedom 2"),
    ("PSP", "Metal Slug Anthology"),
    ("PSP", "Mega Man Maverick Hunter X"),
    ("PSP", "Mega Man Powered Up"),
    ("PSP", "Ultimate Ghosts 'n Goblins"),
    ("PSP", "Power Stone Collection"),
    ("PSP", "Street Fighter Alpha 3 MAX"),
    ("PSP", "Soulcalibur: Broken Destiny"),
    ("PSP", "Mortal Kombat: Unchained"),
    ("PSP", "WipEout Pure"),
    ("PSP", "WipEout Pulse"),
    ("PSP", "OutRun 2006: Coast 2 Coast"),
    ("PSP", "Test Drive Unlimited"),
    ("PSP", "Need for Speed: Carbon - Own the City"),
    ("PSP", "Syphon Filter: Dark Mirror"),
    ("PSP", "Syphon Filter: Logan's Shadow"),
    ("PSP", "Killzone: Liberation"),
    ("PSP", "Resistance: Retribution"),
    ("PSP", "Manhunt 2"),
    ("PSP", "The Warriors"),
    ("PSP", "Driver 76"),
    ("PSP", "Crash Tag Team Racing"),
    ("PSP", "Sonic Rivals"),
    ("PSP", "MediEvil: Resurrection"),
    ("PSP", "Half-Minute Hero"),
    ("PSP", "Corpse Party"),
    ("PSP", "Disgaea: Afternoon of Darkness"),

    # --- Xbox 360 (0A03) ---
    ("Xbox 360", "Alan Wake"),
    ("Xbox 360", "BioShock"),
    ("Xbox 360", "BioShock 2"),
    ("Xbox 360", "Batman: Arkham Asylum"),
    ("Xbox 360", "Batman: Arkham City"),
    ("Xbox 360", "Batman: Arkham Origins"),
    ("Xbox 360", "Call of Duty 4: Modern Warfare"),
    ("Xbox 360", "Call of Duty: Modern Warfare 2"),
    ("Xbox 360", "Call of Duty: Modern Warfare 3"),
    ("Xbox 360", "Call of Duty: Black Ops"),
    ("Xbox 360", "Call of Duty: Black Ops II"),
    ("Xbox 360", "Call of Duty: World at War"),
    ("Xbox 360", "Battlefield: Bad Company 2"),
    ("Xbox 360", "Battlefield 3"),
    ("Xbox 360", "Far Cry 2"),
    ("Xbox 360", "Far Cry 3"),
    ("Xbox 360", "Assassin's Creed"),
    ("Xbox 360", "Assassin's Creed II"),
    ("Xbox 360", "Assassin's Creed: Brotherhood"),
    ("Xbox 360", "Assassin's Creed: Revelations"),
    ("Xbox 360", "Assassin's Creed IV: Black Flag"),
    ("Xbox 360", "Dishonored"),
    ("Xbox 360", "Deus Ex: Human Revolution"),
    ("Xbox 360", "Dragon Age: Origins"),
    ("Xbox 360", "Dragon Age II"),
    ("Xbox 360", "Dark Souls II"),
    ("Xbox 360", "Devil May Cry 4"),
    ("Xbox 360", "DmC: Devil May Cry"),
    ("Xbox 360", "Metal Gear Rising: Revengeance"),
    ("Xbox 360", "Vanquish"),
    ("Xbox 360", "Castlevania: Lords of Shadow"),
    ("Xbox 360", "Darksiders"),
    ("Xbox 360", "Darksiders II"),
    ("Xbox 360", "Prototype"),
    ("Xbox 360", "Prototype 2"),
    ("Xbox 360", "Saints Row 2"),
    ("Xbox 360", "Saints Row: The Third"),
    ("Xbox 360", "Sleeping Dogs"),
    ("Xbox 360", "L.A. Noire"),
    ("Xbox 360", "Mafia II"),
    ("Xbox 360", "Just Cause 2"),
    ("Xbox 360", "Spec Ops: The Line"),
    ("Xbox 360", "Tomb Raider"),
    ("Xbox 360", "Hitman: Absolution"),
    ("Xbox 360", "Crysis"),
    ("Xbox 360", "Crysis 2"),
    ("Xbox 360", "Crysis 3"),
    ("Xbox 360", "Portal 2"),
    ("Xbox 360", "Catherine"),
    ("Xbox 360", "Asura's Wrath"),
    ("Xbox 360", "Lollipop Chainsaw"),
    ("Xbox 360", "Alice: Madness Returns"),
    ("Xbox 360", "Remember Me"),
    ("Xbox 360", "Singularity"),
    ("Xbox 360", "Bulletstorm"),
    ("Xbox 360", "RAGE"),
    ("Xbox 360", "Resident Evil 5"),
    ("Xbox 360", "Resident Evil 6"),
    ("Xbox 360", "Dead Space 3"),
    ("Xbox 360", "Need for Speed: Most Wanted (2005)"),
    ("Xbox 360", "Need for Speed: Carbon"),
    ("Xbox 360", "Need for Speed: Hot Pursuit"),
    ("Xbox 360", "Burnout Paradise"),
    ("Xbox 360", "Burnout Revenge"),
    ("Xbox 360", "FlatOut: Ultimate Carnage"),
    ("Xbox 360", "Soulcalibur IV"),
    ("Xbox 360", "Soulcalibur V"),
    ("Xbox 360", "Tekken Tag Tournament 2"),
    ("Xbox 360", "Injustice: Gods Among Us"),
    ("Xbox 360", "Street Fighter IV"),
    ("Xbox 360", "Ultimate Marvel vs. Capcom 3"),
    ("Xbox 360", "Banjo-Kazooie: Nuts & Bolts"),
    ("Xbox 360", "Crackdown"),
    ("Xbox 360", "Castle Crashers"),
    ("Xbox 360", "Braid"),
    ("Xbox 360", "Shadow Complex"),
    ("Xbox 360", "Trials Evolution"),

    # --- PS2 / GameCube / Wii / N64 / Dreamcast / 3DS / PC & Modern Ports (0A04) ---
    ("Port", "Shadow of the Colossus"),
    ("Port", "ICO"),
    ("Port", "God of War"),
    ("Port", "God of War II"),
    ("Port", "Metal Gear Solid 2: Sons of Liberty"),
    ("Port", "Metal Gear Solid 3: Snake Eater"),
    ("Port", "Silent Hill 2"),
    ("Port", "Silent Hill 3"),
    ("Port", "Silent Hill 4: The Room"),
    ("Port", "Resident Evil 2"),
    ("Port", "Resident Evil 3: Nemesis"),
    ("Port", "Final Fantasy X"),
    ("Port", "Final Fantasy XII"),
    ("Port", "Kingdom Hearts"),
    ("Port", "Kingdom Hearts II"),
    ("Port", "Persona 3 FES"),
    ("Port", "Devil May Cry"),
    ("Port", "Devil May Cry 3: Dante's Awakening"),
    ("Port", "Okami"),
    ("Port", "Jak II"),
    ("Port", "Jak 3"),
    ("Port", "Ratchet & Clank"),
    ("Port", "Burnout 3: Takedown"),
    ("Port", "Need for Speed: Underground"),
    ("Port", "Need for Speed: Underground 2"),
    ("Port", "SSX Tricky"),
    ("Port", "Tony Hawk's Pro Skater 3"),
    ("Port", "Tony Hawk's Underground"),
    ("Port", "Gran Turismo 4"),
    ("Port", "Prince of Persia: The Sands of Time"),
    ("Port", "Prince of Persia: Warrior Within"),
    ("Port", "Beyond Good & Evil"),
    ("Port", "Psychonauts"),
    ("Port", "Super Mario Sunshine"),
    ("Port", "Super Mario Galaxy"),
    ("Port", "Super Mario Galaxy 2"),
    ("Port", "The Legend of Zelda: The Wind Waker"),
    ("Port", "The Legend of Zelda: Twilight Princess"),
    ("Port", "Metroid Prime"),
    ("Port", "Metroid Prime 2: Echoes"),
    ("Port", "Super Smash Bros. Melee"),
    ("Port", "Mario Kart: Double Dash!!"),
    ("Port", "Mario Kart Wii"),
    ("Port", "Luigi's Mansion"),
    ("Port", "F-Zero GX"),
    ("Port", "Fire Emblem: Path of Radiance"),
    ("Port", "Sonic Adventure"),
    ("Port", "Sonic Adventure 2"),
    ("Port", "Jet Set Radio"),
    ("Port", "Shenmue"),
    ("Port", "Crazy Taxi"),
    ("Port", "Skies of Arcadia"),
    ("Port", "Soulcalibur"),
    ("Port", "Marvel vs. Capcom 2: New Age of Heroes"),
    ("Port", "Banjo-Kazooie"),
    ("Port", "GoldenEye 007"),
    ("Port", "Perfect Dark"),
    ("Port", "Conker's Bad Fur Day"),
    ("Port", "Donkey Kong 64"),
    ("Port", "Mario Kart 64"),
    ("Port", "Paper Mario"),
    ("Port", "Diddy Kong Racing"),
    ("Port", "Chrono Trigger"),
    ("Port", "Super Metroid"),
    ("Port", "EarthBound"),
    ("Port", "Castlevania: Symphony of the Night"),
    ("Port", "Final Fantasy VI"),
    ("Port", "Final Fantasy IX"),
    ("Port", "Metal Gear Solid"),
    ("Port", "Crash Bandicoot"),
    ("Port", "Spyro the Dragon"),
    ("Port", "Pokemon Emerald"),
    ("Port", "Pokemon Platinum"),
    ("Port", "Pokemon HeartGold"),
    ("Port", "Pokemon Black 2"),
    ("Port", "The Legend of Zelda: A Link Between Worlds"),
    ("Port", "Kid Icarus: Uprising"),
    ("Port", "Fire Emblem Awakening"),
    ("Port", "Animal Crossing: New Leaf"),
    ("Port", "Monster Hunter 4 Ultimate"),
    ("Port", "Doom II"),
    ("Port", "Quake"),
    ("Port", "Quake II"),
    ("Port", "Quake III Arena"),
    ("Port", "Duke Nukem 3D"),
    ("Port", "System Shock 2"),
    ("Port", "Deus Ex"),
    ("Port", "The Elder Scrolls III: Morrowind"),
    ("Port", "Gothic"),
    ("Port", "Gothic II"),
    ("Port", "StarCraft"),
    ("Port", "Warcraft III: Reign of Chaos"),
    ("Port", "Heroes of Might and Magic III"),
    ("Port", "S.T.A.L.K.E.R.: Shadow of Chernobyl"),
    ("Port", "Counter-Strike"),
    ("Port", "Team Fortress 2"),
    ("Port", "Garry's Mod"),
    ("Port", "Cyberpunk 2077"),
    ("Port", "Elden Ring"),
    ("Port", "Baldur's Gate 3"),
    ("Port", "Sekiro: Shadows Die Twice"),
    ("Port", "Bloodborne"),
    ("Port", "God of War (2018)"),
    ("Port", "God of War Ragnarök"),
    ("Port", "The Last of Us"),
    ("Port", "Ghost of Tsushima"),
    ("Port", "Horizon Zero Dawn"),
    ("Port", "Marvel's Spider-Man"),
    ("Port", "Red Dead Redemption 2"),
    ("Port", "Death Stranding"),
    ("Port", "Control"),
    ("Port", "Alan Wake 2"),
    ("Port", "Resident Evil 2 (2019)"),
    ("Port", "Resident Evil 4 (2023)"),
    ("Port", "Resident Evil Village"),
    ("Port", "Final Fantasy VII Remake"),
    ("Port", "Persona 3 Reload"),
    ("Port", "Metaphor: ReFantazio"),
    ("Port", "Clair Obscur: Expedition 33"),
    ("Port", "Black Myth: Wukong"),
    ("Port", "Lies of P"),
    ("Port", "Armored Core VI: Fires of Rubicon"),
    ("Port", "Palworld"),
    ("Port", "Helldivers 2"),
    ("Port", "Lethal Company"),
    ("Port", "ULTRAKILL"),
    ("Port", "Pizza Tower"),
    ("Port", "OMORI"),
    ("Port", "Rain World"),
    ("Port", "Nine Sols"),
    ("Port", "Hollow Knight: Silksong"),
]


def load_deep_log() -> Dict[str, Any]:
    if DEEP_LOG_PATH.exists():
        try:
            return json.loads(DEEP_LOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "phase1_completed_tids": [],
        "phase2_completed_keys": [],
        "phase2_no_anim_keys": [],
        "uploaded_asset_urls": [],
        "recent_additions": [],
        "stats": {
            "hevc_backgrounds_added": 0,
            "hevc_icons_added": 0,
            "raw_bytes_total": 0,
            "hevc_bytes_total": 0,
            "games_updated": 0,
            "games_created": 0,
        },
        "updatedAt": "",
    }


def save_deep_log(data: Dict[str, Any]) -> None:
    data["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    atomic_write_json(DEEP_LOG_PATH, data)


def load_all_known_uploaded_urls(deep_log: Dict[str, Any]) -> Set[str]:
    urls: Set[str] = set(deep_log.get("uploaded_asset_urls", []))
    for p in (SWITCH_LOG_PATH, PORTS_LOG_PATH):
        if p.exists():
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
                urls.update(d.get("uploaded_asset_urls", []))
            except Exception:
                pass
    return urls


def upload_with_retry(file_path: Path, bucket: str, generate_preview: bool) -> Optional[Dict[str, Any]]:
    """Загружает файл в GitHubMediaStorage с 3 ретраями при временных 502/504/сетевых ошибках."""
    for attempt in range(3):
        try:
            res = GitHubMediaStorage.upload_file(file_path, bucket=bucket, generate_preview=generate_preview)
            if res and res.get("directUrl"):
                return res
        except Exception as e:
            print(f"  [!] Ошибка загрузки ({bucket}, попытка {attempt + 1}/3): {e}")
            time.sleep(3 * (attempt + 1))
    return None


def safe_git_push_deep(added_bg: int, added_icons: int, phase_tag: str) -> bool:
    """Пересобирает турбо-индексы и безопасно пушит обновлённый каталог в origin/main."""
    rebuild_min_catalog()
    tok, _ = GitHubPublisher.get_stored_credentials()
    if not tok:
        print("[!] GitHub токен не найден — пропускаю git push.")
        return False
    auth_url = f"https://x-access-token:{tok.strip()}@github.com/Holy3holy-dev/H3H-Backgrounds.git"
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_EDITOR"] = ":"
    files_to_commit = [
        "catalog/data/catalog.json",
        "catalog/data/catalog.min.json",
        "catalog/data/catalog.min.json.gz",
        "catalog/data/deep_sgdb_hevc_log.json",
        "downloader/romfs/catalog.json",
        "studio/h3h_studio/core/steamgriddb.py",
        "scripts/harvest_deep_all_sgdb.py",
    ]
    existing = [f for f in files_to_commit if (PROJECT_ROOT / f).exists()]
    try:
        subprocess.run(["git", "add", "--"] + existing, cwd=str(PROJECT_ROOT), env=env, check=True)
        diff = subprocess.run(
            ["git", "diff", "--cached", "--name-only"],
            cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, check=True,
        )
        if not diff.stdout.strip():
            print("[*] Нет изменений для коммита.")
            return True
        msg = f"feat(catalog): +{added_bg} HEVC фонов и +{added_icons} HEVC иконок ({phase_tag})"
        subprocess.run(["git", "commit", "-m", msg], cwd=str(PROJECT_ROOT), env=env, check=True)
        subprocess.run(["git", "fetch", auth_url, "main"], cwd=str(PROJECT_ROOT), env=env, check=True, capture_output=True)
        subprocess.run(["git", "merge", "FETCH_HEAD", "--no-edit"], cwd=str(PROJECT_ROOT), env=env, check=True)
        subprocess.run(["git", "push", auth_url, "HEAD:main"], cwd=str(PROJECT_ROOT), env=env, check=True, capture_output=True)
        print(f"[OK] Каталог отправлен в GitHub main ({msg})")
        return True
    except Exception as e:
        print(f"[!] Ошибка git push: {e}")
        return False


def count_game_hevc_assets(g_entry: Optional[Dict[str, Any]]) -> Tuple[int, int]:
    """Возвращает (кол-во HEVC-фонов, кол-во уникальных видеоиконок) у записи каталога."""
    if not g_entry:
        return 0, 0
    bg_cnt = 0
    icon_urls: Set[str] = set()
    for v in g_entry.get("variants", []):
        is_pure_icon = str(v.get("id", "")).startswith("icon-") or (v.get("width") == 256 and v.get("height") == 256)
        if not is_pure_icon and str(v.get("codec", "")).lower() in ("hevc", "h265"):
            bg_cnt += 1
        iu = v.get("iconUrl") or (v.get("url") if is_pure_icon else "")
        if iu:
            icon_urls.add(iu)
    return bg_cnt, len(icon_urls)


def harvest_game_deep(
    client: SteamGridDBClient,
    sgdb_id: int,
    sgdb_name: str,
    target_tid: str,
    platform_label: str,
    catalog: Dict[str, Any],
    games_list: List[Dict[str, Any]],
    games_by_tid: Dict[str, Dict[str, Any]],
    games_by_norm: Dict[str, Dict[str, Any]],
    uploaded_urls: Set[str],
    deep_log: Dict[str, Any],
    max_total_bg: int,
    max_total_icons: int,
    dry_run: bool = False,
) -> Tuple[int, int, bool]:
    """
    Добирает для одной игры все оставшиеся уникальные HEVC-фоны (до max_total_bg)
    и уникальные HEVC-иконки (до max_total_icons).
    Возвращает (added_bg, added_icons, created_new_game).
    """
    existing_entry = games_by_tid.get(target_tid)
    cur_bg, cur_icons = count_game_hevc_assets(existing_entry)
    need_bg = max(0, max_total_bg - cur_bg)
    need_icons = max(0, max_total_icons - cur_icons)

    if need_bg == 0 and need_icons == 0:
        print(f"  [=] Уже максимум ({cur_bg} HEVC фонов, {cur_icons} иконок) — пропуск.")
        return 0, 0, False

    bg_candidates: List[Tuple[int, int, str, Dict[str, Any]]] = []
    if need_bg > 0:
        heroes = client.get_animated_heroes(sgdb_id, max_pages=2)
        wide_grids = client.get_animated_wide_grids(sgdb_id, max_pages=2)
        for h in heroes:
            u = h.get("url", "")
            if u and u not in uploaded_urls:
                bg_candidates.append((2, int(h.get("score") or 0), "Hero", h))
        for wg in wide_grids:
            u = wg.get("url", "")
            if u and u not in uploaded_urls:
                bg_candidates.append((1, int(wg.get("score") or 0), "WideGrid", wg))
        bg_candidates.sort(key=lambda x: (x[0], x[1], int(x[3].get("width") or 0)), reverse=True)

    icon_pool: List[Tuple[int, int, bool, Dict[str, Any]]] = []
    if need_icons > 0:
        sq_grids = client.get_animated_square_grids(sgdb_id, max_pages=2)
        port_grids = client.get_animated_portrait_grids(sgdb_id, max_pages=2)
        for g_item in sq_grids:
            u = g_item.get("url", "")
            if u and u not in uploaded_urls:
                icon_pool.append((2, int(g_item.get("score") or 0), False, g_item))
        for g_item in port_grids:
            u = g_item.get("url", "")
            if u and u not in uploaded_urls:
                icon_pool.append((1, int(g_item.get("score") or 0), True, g_item))
        icon_pool.sort(key=lambda x: (x[0], x[1]), reverse=True)

    if not bg_candidates and not icon_pool:
        print("  [-] Новых уникальных анимаций больше нет.")
        return 0, 0, False

    print(f"  [*] Найдено новых кандидатов: фонов={len(bg_candidates)} (берём до {need_bg}), иконок={len(icon_pool)} (берём до {need_icons})")

    # 1. Конвертируем и загружаем новые уникальные иконки (до need_icons)
    uploaded_icons: List[Dict[str, Any]] = []
    added_icons = 0
    for _, score, is_port, ic_item in icon_pool:
        if added_icons >= need_icons:
            break
        ic_url = ic_item["url"]
        ic_hash = hashlib.md5(ic_url.encode()).hexdigest()[:8]
        ic_mp4 = STAGE_DIR / f"deep_icon_{target_tid}_{ic_hash}.mp4"
        print(f"  -> Иконка 256x256 HEVC ({'Portrait' if is_port else 'Square'}, score={score})...")
        ic_info = client.download_and_convert_icon_hevc(ic_url, ic_mp4, is_portrait=is_port, crf=21)
        if not ic_info:
            continue
        raw_kb = ic_info.get("raw_bytes", 0) // 1024
        out_kb = ic_info.get("size_bytes", 0) // 1024
        print(f"     [HEVC Icon] {raw_kb} КБ -> {out_kb} КБ ({ic_info.get('duration', 0)}с)")
        if dry_run:
            ic_mp4.unlink(missing_ok=True)
            uploaded_icons.append({"url": f"dry://icon/{ic_hash}", "sizeBytes": ic_info["size_bytes"], "hash": ic_hash})
            added_icons += 1
            continue
        try:
            up_ic = upload_with_retry(ic_mp4, bucket="icons", generate_preview=False)
            if up_ic:
                uploaded_icons.append({
                    "url": up_ic["directUrl"],
                    "sizeBytes": ic_info["size_bytes"],
                    "hash": ic_hash,
                    "raw_kb": raw_kb,
                    "out_kb": out_kb,
                })
                uploaded_urls.add(ic_url)
                added_icons += 1
                deep_log["stats"]["hevc_icons_added"] += 1
                deep_log["stats"]["raw_bytes_total"] += ic_info.get("raw_bytes", 0)
                deep_log["stats"]["hevc_bytes_total"] += ic_info.get("size_bytes", 0)
        finally:
            ic_mp4.unlink(missing_ok=True)

    # 2. Конвертируем и загружаем новые уникальные HEVC-фоны (до need_bg)
    added_bg = 0
    created_new_game = False
    icon_cursor = 0

    for _, score, kind_lbl, bg_item in bg_candidates:
        if added_bg >= need_bg:
            break
        art_url = bg_item["url"]
        var_id = "sgdb_" + hashlib.md5(art_url.encode()).hexdigest()[:10]
        out_mp4 = STAGE_DIR / f"deep_{var_id}.mp4"
        author_name = (bg_item.get("author") or {}).get("name") or "SteamGridDB"
        print(f"  -> Фон {kind_lbl} ({bg_item.get('width')}x{bg_item.get('height')}, score={score}) в 720p HEVC...")
        info = client.download_and_convert_hevc(art_url, out_mp4, max_duration_sec=20.0, codec="hevc", crf=21)
        if not info:
            continue
        raw_kb = info.get("raw_bytes", 0) // 1024
        out_kb = info.get("size_bytes", 0) // 1024
        ratio_x = round(info.get("raw_bytes", 1) / max(1, info.get("size_bytes", 1)), 1)
        print(f"     [HEVC 720p] {raw_kb} КБ -> {out_kb} КБ (сжатие {ratio_x}x, {info.get('duration', 0)}с)")

        if dry_run:
            out_mp4.unlink(missing_ok=True)
            added_bg += 1
            continue

        try:
            up_res = upload_with_retry(out_mp4, bucket="main", generate_preview=True)
            if not up_res:
                continue
            direct_url = up_res["directUrl"]
            preview_url = up_res.get("previewUrl", "")
        finally:
            out_mp4.unlink(missing_ok=True)

        if target_tid not in games_by_tid:
            new_game = {
                "titleId": target_tid,
                "title": sgdb_name,
                "publisher": platform_label,
                "variants": [],
            }
            games_list.append(new_game)
            games_by_tid[target_tid] = new_game
            games_by_norm[norm_title(sgdb_name)] = new_game
            created_new_game = True

        g_entry = games_by_tid[target_tid]
        var_num = len(g_entry["variants"]) + 1
        variant_entry: Dict[str, Any] = {
            "id": var_id,
            "name": f"SteamGridDB {kind_lbl} #{var_num}",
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
            "notes": f"{platform_label} HEVC (hvc1) из SteamGridDB {kind_lbl} ({raw_kb}КБ -> {out_kb}КБ)",
        }
        if icon_cursor < len(uploaded_icons):
            ic = uploaded_icons[icon_cursor]
            icon_cursor += 1
            variant_entry["hasIcon"] = True
            variant_entry["iconUrl"] = ic["url"]
            variant_entry["iconSizeBytes"] = ic["sizeBytes"]
            variant_entry["iconCodec"] = "hevc"
            variant_entry["iconWidth"] = 256
            variant_entry["iconHeight"] = 256

        g_entry["variants"].append(variant_entry)
        uploaded_urls.add(art_url)
        added_bg += 1
        deep_log["stats"]["hevc_backgrounds_added"] += 1
        deep_log["stats"]["raw_bytes_total"] += info.get("raw_bytes", 0)
        deep_log["stats"]["hevc_bytes_total"] += info.get("size_bytes", 0)

    # 3. Оставшиеся уникальные иконки привязываем к вариантам без iconUrl или добавляем как чистые 4IFIR Video Icon
    if not dry_run and icon_cursor < len(uploaded_icons):
        if target_tid not in games_by_tid:
            new_game = {
                "titleId": target_tid,
                "title": sgdb_name,
                "publisher": platform_label,
                "variants": [],
            }
            games_list.append(new_game)
            games_by_tid[target_tid] = new_game
            games_by_norm[norm_title(sgdb_name)] = new_game
            created_new_game = True

        g_entry = games_by_tid[target_tid]
        for ic in uploaded_icons[icon_cursor:]:
            attached = False
            for v in g_entry["variants"]:
                if not v.get("iconUrl"):
                    v["hasIcon"] = True
                    v["iconUrl"] = ic["url"]
                    v["iconSizeBytes"] = ic["sizeBytes"]
                    v["iconCodec"] = "hevc"
                    v["iconWidth"] = 256
                    v["iconHeight"] = 256
                    attached = True
                    break
            if not attached:
                g_entry["variants"].append({
                    "id": f"icon-sgdb-{ic['hash']}",
                    "name": f"4IFIR HQ Video Icon #{len(g_entry['variants']) + 1}",
                    "style": "4IFIR Video Icon",
                    "version": "1.0",
                    "url": ic["url"],
                    "previewUrl": "",
                    "sizeBytes": ic["sizeBytes"],
                    "sha256": "",
                    "durationSec": 6.0,
                    "author": "SGDB/4IFIR",
                    "codec": "hevc",
                    "width": 256,
                    "height": 256,
                    "fps": 30.0,
                    "hasAudio": False,
                    "hasIcon": True,
                    "iconUrl": ic["url"],
                    "iconSizeBytes": ic["sizeBytes"],
                    "iconCodec": "hevc",
                    "iconWidth": 256,
                    "iconHeight": 256,
                    "notes": f"{platform_label} HQ 256x256 HEVC icon ({ic.get('raw_kb', 0)}КБ -> {ic.get('out_kb', 0)}КБ)",
                })

    if not dry_run and (added_bg > 0 or added_icons > 0):
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        catalog["updatedAt"] = now_iso
        catalog["lastUpdated"] = now_iso
        catalog["totalGames"] = len(games_list)
        catalog["totalVariants"] = sum(len(g.get("variants", [])) for g in games_list)
        atomic_write_json(CATALOG_PATH, catalog)
        if created_new_game:
            deep_log["stats"]["games_created"] += 1
        else:
            deep_log["stats"]["games_updated"] += 1
        deep_log["recent_additions"].append({
            "time": now_iso,
            "platform": platform_label,
            "title": sgdb_name,
            "titleId": target_tid,
            "bg": added_bg,
            "icons": added_icons,
        })
        deep_log["recent_additions"] = deep_log["recent_additions"][-200:]
        deep_log["uploaded_asset_urls"] = sorted(uploaded_urls)
        save_deep_log(deep_log)

    return added_bg, added_icons, created_new_game


def build_phase1_queue(
    games_by_tid: Dict[str, Dict[str, Any]],
    completed_tids: Set[str],
) -> List[Tuple[str, str, str]]:
    """
    Формирует приоритетную очередь Фазы 1 (titleId, displayTitle, platformLabel):
    все игры каталога, у которых уже есть хотя бы 1 HEVC-вариант со SteamGridDB
    (сначала топовые хиты, потом по числу вариантов).
    """
    candidate_tids: Set[str] = set()
    if SWITCH_LOG_PATH.exists():
        try:
            d = json.loads(SWITCH_LOG_PATH.read_text(encoding="utf-8"))
            candidate_tids.update(d.get("processed_title_ids", []))
        except Exception:
            pass
    if PORTS_LOG_PATH.exists():
        try:
            d = json.loads(PORTS_LOG_PATH.read_text(encoding="utf-8"))
            for item in d.get("added_games", []):
                if item.get("titleId"):
                    candidate_tids.add(item["titleId"])
        except Exception:
            pass
    for tid, g in games_by_tid.items():
        if tid == "0000000000000000":
            continue
        if any("sgdb" in str(v.get("id", "")).lower() or "steamgriddb" in str(v.get("style", "")).lower() for v in g.get("variants", [])):
            candidate_tids.add(tid)

    priority_norms = [norm_title(k) for k in PRIORITY_HIT_KEYWORDS]

    def rank_tid(tid: str) -> Tuple[int, int, str]:
        g = games_by_tid.get(tid, {})
        title = str(g.get("title", ""))
        tn = norm_title(title)
        prio_idx = 9999
        for i, kw in enumerate(priority_norms):
            if tn == kw or kw in tn:
                prio_idx = i
                break
        return (prio_idx, -len(g.get("variants", [])), title.lower())

    out: List[Tuple[str, str, str]] = []
    for tid in sorted(candidate_tids, key=rank_tid):
        if tid in completed_tids:
            continue
        g = games_by_tid.get(tid)
        if not g:
            continue
        title = str(g.get("title", "")).strip()
        if not title:
            continue
        pub = str(g.get("publisher", "")).strip() or "Nintendo Switch"
        if tid.startswith("0A01"):
            pub = "PS Vita"
        elif tid.startswith("0A02"):
            pub = "PSP"
        elif tid.startswith("0A03"):
            pub = "Xbox 360"
        elif tid.startswith("0A04"):
            pub = "Port"
        out.append((tid, title, pub))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="H3H Deep SteamGridDB HEVC Master Harvester (все варианты + расширенные порты)")
    parser.add_argument("--max-bg", type=int, default=12, help="Максимум HEVC-фонов на одну игру (всего)")
    parser.add_argument("--max-icons", type=int, default=5, help="Максимум уникальных HEVC-иконок на одну игру (всего)")
    parser.add_argument("--push-every", type=int, default=20, help="Пушить в GitHub main после каждых N новых ассетов")
    parser.add_argument("--dry-run", action="store_true", help="Тестовый прогон без загрузки и изменений")
    parser.add_argument("--no-push", action="store_true", help="Не делать git push")
    args = parser.parse_args()

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    games_list: List[Dict[str, Any]] = catalog.get("games", [])
    games_by_tid: Dict[str, Dict[str, Any]] = {
        str(g.get("titleId", "")).strip().upper(): g for g in games_list
    }
    games_by_norm: Dict[str, Dict[str, Any]] = {}
    for g in games_list:
        nk = norm_title(g.get("title", ""))
        if nk and nk not in games_by_norm:
            games_by_norm[nk] = g

    deep_log = load_deep_log()
    p1_done: Set[str] = set(deep_log.get("phase1_completed_tids", []))
    p2_done: Set[str] = set(deep_log.get("phase2_completed_keys", []))
    p2_no_anim: Set[str] = set(deep_log.get("phase2_no_anim_keys", []))
    uploaded_urls = load_all_known_uploaded_urls(deep_log)

    client = SteamGridDBClient()
    pending_bg = 0
    pending_icons = 0

    def maybe_push(phase_tag: str, force: bool = False) -> None:
        nonlocal pending_bg, pending_icons
        if args.dry_run or args.no_push:
            return
        total_pending = pending_bg + pending_icons
        if total_pending == 0:
            return
        if force or total_pending >= args.push_every:
            print(f"\n[*] Промежуточная публикация ({phase_tag}): +{pending_bg} фонов, +{pending_icons} иконок...")
            if safe_git_push_deep(pending_bg, pending_icons, phase_tag):
                pending_bg = 0
                pending_icons = 0

    # =========================================================================
    # ФАЗА 1: Глубокий добор ВСЕХ вариантов со SteamGridDB для подтверждённых игр
    # =========================================================================
    p1_queue = build_phase1_queue(games_by_tid, p1_done)
    print("=" * 70)
    print(f"[ФАЗА 1: DEEP ENRICH] Игр в очереди на добор всех вариантов: {len(p1_queue)} (лимит: {args.max_bg} фонов, {args.max_icons} иконок/игру)")
    print("=" * 70)

    for idx, (tid, raw_title, pub) in enumerate(p1_queue, 1):
        client.reset_error_flag()
        search_title = clean_game_title(raw_title) or raw_title
        print(f"\n[P1 {idx}/{len(p1_queue)}] {raw_title} ({tid}) -> поиск '{search_title}'...")
        sgdb_game = strict_match_sgdb(client, search_title)
        if not sgdb_game:
            if client.had_network_error:
                print("  [!] Сетевая ошибка — оставляю на повтор.")
                continue
            print("  [-] Точного совпадения в SteamGridDB не найдено.")
            p1_done.add(tid)
            deep_log["phase1_completed_tids"] = sorted(p1_done)
            if not args.dry_run:
                save_deep_log(deep_log)
            continue

        sgdb_id = int(sgdb_game["id"])
        sgdb_name = sgdb_game.get("name", search_title)
        print(f"  [+] Match: {sgdb_name} (id={sgdb_id})")

        bg_add, ic_add, _ = harvest_game_deep(
            client=client,
            sgdb_id=sgdb_id,
            sgdb_name=raw_title,
            target_tid=tid,
            platform_label=pub,
            catalog=catalog,
            games_list=games_list,
            games_by_tid=games_by_tid,
            games_by_norm=games_by_norm,
            uploaded_urls=uploaded_urls,
            deep_log=deep_log,
            max_total_bg=args.max_bg,
            max_total_icons=args.max_icons,
            dry_run=args.dry_run,
        )
        pending_bg += bg_add
        pending_icons += ic_add

        if not client.had_network_error:
            p1_done.add(tid)
            deep_log["phase1_completed_tids"] = sorted(p1_done)
            if not args.dry_run:
                save_deep_log(deep_log)
        else:
            print("  [!] Была временная сетевая ошибка — повторим позже.")

        maybe_push("Deep SteamGridDB HEVC")
        time.sleep(0.35)

    maybe_push("Deep SteamGridDB HEVC", force=True)

    # =========================================================================
    # ФАЗА 2: Расширенная база ~220+ портов PS Vita / PSP / Xbox 360 / Классика
    # =========================================================================
    p2_queue = [
        (plat, title) for plat, title in EXPANDED_PORTS
        if f"{plat}:{title}" not in p2_done and f"{plat}:{title}" not in p2_no_anim
    ]
    print("\n" + "=" * 70)
    print(f"[ФАЗА 2: EXPANDED PORTS] Игр в очереди (Vita/PSP/X360/Ports): {len(p2_queue)}")
    print("=" * 70)

    for idx, (platform, title) in enumerate(p2_queue, 1):
        key = f"{platform}:{title}"
        client.reset_error_flag()
        t_norm = norm_title(title)
        existing_same = games_by_norm.get(t_norm)

        print(f"\n[P2 {idx}/{len(p2_queue)}] [{platform}] {title} -> поиск в SteamGridDB...")
        sgdb_game = strict_match_sgdb(client, title)
        if not sgdb_game:
            if client.had_network_error:
                print("  [!] Сетевая ошибка — оставляю на повтор.")
                continue
            print("  [-] Нет точного совпадения.")
            p2_no_anim.add(key)
            deep_log["phase2_no_anim_keys"] = sorted(p2_no_anim)
            if not args.dry_run:
                save_deep_log(deep_log)
            continue

        sgdb_id = int(sgdb_game["id"])
        sgdb_name = sgdb_game.get("name", title)
        prefix = PLATFORM_PREFIX[platform]
        target_tid = existing_same["titleId"] if existing_same else f"{prefix}0000{sgdb_id:08X}"
        eff_label = (existing_same.get("publisher") or platform) if existing_same else platform
        print(f"  [+] Match: {sgdb_name} (id={sgdb_id}) -> {target_tid}")

        bg_add, ic_add, _ = harvest_game_deep(
            client=client,
            sgdb_id=sgdb_id,
            sgdb_name=sgdb_name,
            target_tid=target_tid,
            platform_label=eff_label,
            catalog=catalog,
            games_list=games_list,
            games_by_tid=games_by_tid,
            games_by_norm=games_by_norm,
            uploaded_urls=uploaded_urls,
            deep_log=deep_log,
            max_total_bg=args.max_bg,
            max_total_icons=args.max_icons,
            dry_run=args.dry_run,
        )
        pending_bg += bg_add
        pending_icons += ic_add

        if not client.had_network_error:
            if bg_add > 0 or ic_add > 0 or existing_same is not None:
                p2_done.add(key)
                deep_log["phase2_completed_keys"] = sorted(p2_done)
            else:
                p2_no_anim.add(key)
                deep_log["phase2_no_anim_keys"] = sorted(p2_no_anim)
            if not args.dry_run:
                save_deep_log(deep_log)

        maybe_push(f"{platform} & Ports HEVC")
        time.sleep(0.35)

    maybe_push("Deep SteamGridDB & Ports HEVC", force=True)

    st = deep_log["stats"]
    raw_mb = st["raw_bytes_total"] / (1024 * 1024)
    hevc_mb = st["hevc_bytes_total"] / (1024 * 1024)
    print("\n" + "=" * 70)
    print(
        f"[DEEP HARVEST ЗАВЕРШЁН] +фонов: {st['hevc_backgrounds_added']} | "
        f"+иконок: {st['hevc_icons_added']} | обновлено игр: {st['games_updated']} | "
        f"новых портов: {st['games_created']}"
    )
    if hevc_mb > 0:
        print(f"[ЭКОНОМИЯ HEVC] {raw_mb:.1f} МБ -> {hevc_mb:.1f} МБ ({raw_mb / max(0.01, hevc_mb):.1f}x компактнее)")
    print("=" * 70)


if __name__ == "__main__":
    main()
