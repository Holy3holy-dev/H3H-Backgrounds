"""
H3H SteamGridDB -> HEVC (H.265) харвестер для портов и форвардеров:
  - PS Vita  (виртуальный префикс Title ID: 0A010000{sgdb_id:08X})
  - PSP      (виртуальный префикс Title ID: 0A020000{sgdb_id:08X})
  - Xbox 360 (виртуальный префикс Title ID: 0A030000{sgdb_id:08X})
  - PC/Port  (виртуальный префикс Title ID: 0A040000{sgdb_id:08X})

Совместимо с авто-матчингом по названию из NACP в H3H-Backgrounds v1.8.0+.
Не создаёт дублей: если игра уже есть в Switch-каталоге, обогащает её напрямую
(если нет HEVC) либо пропускает (авто-матчинг v1.8.0 подхватит её автоматически).
"""

import argparse
import hashlib
import json
import os
import re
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

from h3h_studio.core.github_storage import GitHubMediaStorage
from h3h_studio.core.steamgriddb import SteamGridDBClient
from scripts.harvest_steamgriddb_hevc import (
    CATALOG_PATH,
    STAGE_DIR,
    atomic_write_json,
    rebuild_min_catalog,
    safe_git_push,
)

PORTS_LOG_PATH = PROJECT_ROOT / "catalog" / "data" / "ports_hevc_log.json"

PLATFORM_PREFIX = {
    "PS Vita": "0A01",
    "PSP": "0A02",
    "Xbox 360": "0A03",
    "Port": "0A04",
}

PORT_GAMES: List[Tuple[str, str]] = [
    # --- PS Vita (0A01) ---
    ("PS Vita", "Uncharted: Golden Abyss"),
    ("PS Vita", "Gravity Rush"),
    ("PS Vita", "Killzone: Mercenary"),
    ("PS Vita", "Tearaway"),
    ("PS Vita", "WipEout 2048"),
    ("PS Vita", "Soul Sacrifice Delta"),
    ("PS Vita", "Freedom Wars"),
    ("PS Vita", "LittleBigPlanet PS Vita"),
    ("PS Vita", "Sly Cooper: Thieves in Time"),
    ("PS Vita", "Muramasa Rebirth"),
    ("PS Vita", "Odin Sphere Leifthrasir"),
    ("PS Vita", "Dragon's Crown"),
    ("PS Vita", "Unit 13"),
    ("PS Vita", "Resistance: Burning Skies"),
    ("PS Vita", "PlayStation All-Stars Battle Royale"),
    ("PS Vita", "Ratchet & Clank Collection"),
    ("PS Vita", "Jak and Daxter Collection"),
    ("PS Vita", "God of War Collection"),
    ("PS Vita", "Metal Gear Solid HD Collection"),
    ("PS Vita", "Assassin's Creed III: Liberation"),
    ("PS Vita", "Call of Duty: Black Ops: Declassified"),
    ("PS Vita", "Need for Speed: Most Wanted"),
    ("PS Vita", "Mortal Kombat"),
    ("PS Vita", "Dead or Alive 5 Plus"),
    ("PS Vita", "Street Fighter X Tekken"),
    ("PS Vita", "Super Stardust Delta"),
    ("PS Vita", "Toukiden: Kiwami"),

    # --- PSP (0A02) ---
    ("PSP", "God of War: Chains of Olympus"),
    ("PSP", "God of War: Ghost of Sparta"),
    ("PSP", "Grand Theft Auto: Liberty City Stories"),
    ("PSP", "Grand Theft Auto: Vice City Stories"),
    ("PSP", "Grand Theft Auto: Chinatown Wars"),
    ("PSP", "Metal Gear Solid: Peace Walker"),
    ("PSP", "Metal Gear Solid: Portable Ops"),
    ("PSP", "Daxter"),
    ("PSP", "Ratchet & Clank: Size Matters"),
    ("PSP", "Secret Agent Clank"),
    ("PSP", "Tekken: Dark Resurrection"),
    ("PSP", "Tekken 6"),
    ("PSP", "Gran Turismo"),
    ("PSP", "Burnout Legends"),
    ("PSP", "Burnout Dominator"),
    ("PSP", "Midnight Club: L.A. Remix"),
    ("PSP", "Midnight Club 3: DUB Edition"),
    ("PSP", "Need for Speed: Underground Rivals"),
    ("PSP", "Silent Hill: Origins"),
    ("PSP", "Silent Hill: Shattered Memories"),
    ("PSP", "Patapon"),
    ("PSP", "Patapon 2"),
    ("PSP", "Patapon 3"),
    ("PSP", "LocoRoco"),
    ("PSP", "LocoRoco 2"),
    ("PSP", "Monster Hunter Freedom Unite"),
    ("PSP", "Monster Hunter Portable 3rd"),
    ("PSP", "Kingdom Hearts: Birth by Sleep"),
    ("PSP", "Final Fantasy Tactics: The War of the Lions"),
    ("PSP", "Dissidia 012 Final Fantasy"),
    ("PSP", "The 3rd Birthday"),
    ("PSP", "Star Wars: Battlefront II"),
    ("PSP", "Castlevania: The Dracula X Chronicles"),
    ("PSP", "Jeanne d'Arc"),
    ("PSP", "Valkyria Chronicles II"),
    ("PSP", "Dante's Inferno"),
    ("PSP", "Def Jam: Fight for NY"),

    # --- Xbox 360 (0A03) ---
    ("Xbox 360", "Sonic Unleashed"),
    ("Xbox 360", "Sonic Generations"),
    ("Xbox 360", "Sonic the Hedgehog (2006)"),
    ("Xbox 360", "Grand Theft Auto IV"),
    ("Xbox 360", "Grand Theft Auto V"),
    ("Xbox 360", "Halo 3"),
    ("Xbox 360", "Halo: Reach"),
    ("Xbox 360", "Halo 3: ODST"),
    ("Xbox 360", "Halo 4"),
    ("Xbox 360", "Gears of War"),
    ("Xbox 360", "Gears of War 2"),
    ("Xbox 360", "Gears of War 3"),
    ("Xbox 360", "Fable II"),
    ("Xbox 360", "Fable III"),
    ("Xbox 360", "Forza Horizon"),
    ("Xbox 360", "Forza Motorsport 4"),
    ("Xbox 360", "Lost Odyssey"),
    ("Xbox 360", "Blue Dragon"),
    ("Xbox 360", "Dead Space"),
    ("Xbox 360", "Dead Space 2"),
    ("Xbox 360", "Mass Effect"),
    ("Xbox 360", "Mass Effect 2"),
    ("Xbox 360", "Mass Effect 3"),
    ("Xbox 360", "Fallout 3"),
    ("Xbox 360", "Fallout: New Vegas"),
    ("Xbox 360", "The Elder Scrolls IV: Oblivion"),
    ("Xbox 360", "Dead Rising"),
    ("Xbox 360", "Left 4 Dead 2"),
    ("Xbox 360", "Max Payne 3"),
    ("Xbox 360", "Bully: Scholarship Edition"),
    ("Xbox 360", "Midnight Club: Los Angeles"),
    ("Xbox 360", "Project Gotham Racing 4"),
    ("Xbox 360", "Skate 3"),
    ("Xbox 360", "Ninja Gaiden II"),
    ("Xbox 360", "Mirror's Edge"),
    ("Xbox 360", "Tom Clancy's Splinter Cell: Blacklist"),
    ("Xbox 360", "Fight Night Champion"),
    ("Xbox 360", "Blur"),
    ("Xbox 360", "Split/Second"),

    # --- Homebrew / PC Ports (0A04) ---
    ("Port", "Half-Life 2"),
    ("Port", "Half-Life"),
    ("Port", "Max Payne"),
    ("Port", "Fallout"),
    ("Port", "Fallout 2"),
    ("Port", "The Simpsons: Hit & Run"),
    ("Port", "Super Mario 64"),
    ("Port", "The Legend of Zelda: Ocarina of Time"),
    ("Port", "The Legend of Zelda: Majora's Mask"),
    ("Port", "Star Fox 64"),
    ("Port", "Jak and Daxter: The Precursor Legacy"),
]

ROMAN_MAP = {
    "ii": "2", "iii": "3", "iv": "4", "vi": "6", "vii": "7",
    "viii": "8", "ix": "9", "xi": "11", "xii": "12",
}


def norm_title(s: str) -> str:
    s = (s or "").replace("'", "").replace("’", "").replace("&", " and ")
    s = re.sub(r"\[[^\]]*\]", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    toks = [ROMAN_MAP.get(t, t) for t in s.split()]
    return " ".join(toks)


def extract_numbers(norm_s: str) -> List[str]:
    return [t for t in norm_s.split() if t.isdigit()]


def strict_match_sgdb(client: SteamGridDBClient, title: str) -> Optional[Dict[str, Any]]:
    """Ищет точное совпадение в SteamGridDB со строгой проверкой номеров частей."""
    results = client.search_game(title)
    if not results:
        return None
    t_norm = norm_title(title)
    t_nums = extract_numbers(t_norm)
    best_item = None
    best_score = 0.0

    for item in results[:10]:
        cname = item.get("name", "")
        c_norm = norm_title(cname)
        if not c_norm:
            continue
        if c_norm == t_norm:
            return item
        c_nums = extract_numbers(c_norm)
        # Защита от путаницы частей (например Halo 3 vs Halo 4, Fallout 2 vs Fallout 3)
        if t_nums != c_nums:
            continue
        ratio = SequenceMatcher(None, t_norm, c_norm).ratio()
        t_words = set(t_norm.split())
        c_words = set(c_norm.split())
        if t_words and c_words:
            overlap = len(t_words & c_words) / max(len(t_words), len(c_words))
            ratio = max(ratio, overlap * 0.95)
        if ratio > best_score:
            best_score = ratio
            best_item = item

    if best_item and best_score >= 0.78:
        return best_item
    return None


def load_ports_log() -> Dict[str, Any]:
    if PORTS_LOG_PATH.exists():
        try:
            return json.loads(PORTS_LOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "processed_keys": [],
        "no_animated_keys": [],
        "uploaded_asset_urls": [],
        "added_games": [],
        "stats": {
            "hevc_backgrounds_added": 0,
            "hevc_icons_added": 0,
            "raw_bytes_total": 0,
            "hevc_bytes_total": 0,
            "games_added_or_enriched": 0,
        },
        "updatedAt": "",
    }


def save_ports_log(log_data: Dict[str, Any]) -> None:
    log_data["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    atomic_write_json(PORTS_LOG_PATH, log_data)


def main() -> None:
    parser = argparse.ArgumentParser(description="SteamGridDB HEVC Harvester для PS Vita / PSP / Xbox 360 / Ports")
    parser.add_argument("--platforms", nargs="*", default=None, help="Фильтр платформ, напр.: 'PS Vita' PSP 'Xbox 360' Port")
    parser.add_argument("--limit-games", type=int, default=120, help="Сколько игр проверить за прогон")
    parser.add_argument("--max-per-game", type=int, default=2, help="Максимум HEVC-фонов на игру")
    parser.add_argument("--no-push", action="store_true", help="Не пушить в GitHub автоматически")
    parser.add_argument("--dry-run", action="store_true", help="Тестовый прогон без изменений")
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

    log_data = load_ports_log()
    processed_keys: Set[str] = set(log_data.get("processed_keys", []))
    no_anim_keys: Set[str] = set(log_data.get("no_animated_keys", []))
    uploaded_urls: Set[str] = set(log_data.get("uploaded_asset_urls", []))

    client = SteamGridDBClient()
    added_bg = 0
    added_icons = 0
    checked = 0

    selected_platforms = set(args.platforms) if args.platforms else set(PLATFORM_PREFIX.keys())

    for platform, title in PORT_GAMES:
        if platform not in selected_platforms:
            continue
        if checked >= args.limit_games:
            break

        key = f"{platform}:{title}"
        if key in processed_keys or key in no_anim_keys:
            continue

        checked += 1
        client.reset_error_flag()
        t_norm = norm_title(title)

        # Проверяем, есть ли уже эта игра в каталоге (например, Switch-версия)
        existing_same = games_by_norm.get(t_norm)
        if existing_same:
            has_hevc = any(str(v.get("codec", "")).lower() == "hevc" for v in existing_same.get("variants", []))
            has_ico = any(v.get("iconUrl") for v in existing_same.get("variants", []))
            if has_hevc and has_ico:
                print(f"[{checked}] [{platform}] {title} -> уже есть HEVC + иконка в каталоге ({existing_same['titleId']}), пропуск.")
                processed_keys.add(key)
                log_data["processed_keys"] = sorted(processed_keys)
                save_ports_log(log_data)
                continue

        print(f"\n[{checked}] [{platform}] {title} -> поиск в SteamGridDB...")
        sgdb_game = strict_match_sgdb(client, title)
        if not sgdb_game:
            if client.had_network_error:
                print("  [!] Сетевая ошибка, оставляю на повтор.")
            else:
                print("  [-] Не найдено точного совпадения.")
                no_anim_keys.add(key)
                log_data["no_animated_keys"] = sorted(no_anim_keys)
                save_ports_log(log_data)
            continue

        sgdb_id = int(sgdb_game["id"])
        sgdb_name = sgdb_game.get("name", title)
        prefix = PLATFORM_PREFIX[platform]
        target_tid = existing_same["titleId"] if existing_same else f"{prefix}0000{sgdb_id:08X}"
        print(f"  [+] Match: {sgdb_name} (id={sgdb_id}) -> Title ID {target_tid}")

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
        bg_candidates.sort(key=lambda x: (x[0], x[1], int(x[3].get("width") or 0)), reverse=True)

        # Иконка 256x256 HEVC
        existing_entry = games_by_tid.get(target_tid)
        game_has_icon = bool(existing_entry and any(v.get("iconUrl") for v in existing_entry.get("variants", [])))
        icon_uploaded_info: Optional[Dict[str, Any]] = None
        icon_added_here = False

        if not game_has_icon:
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
                ic_mp4 = STAGE_DIR / f"port_icon_{target_tid}_{ic_hash}.mp4"
                print(f"  -> Конвертация иконки 256x256 HEVC ({'Portrait' if is_port else 'Square'})...")
                ic_info = client.download_and_convert_icon_hevc(ic_url, ic_mp4, is_portrait=is_port, crf=21)
                if not ic_info:
                    continue
                print(f"     [HEVC Icon] {ic_info.get('raw_bytes', 0)//1024} КБ -> {ic_info.get('size_bytes', 0)//1024} КБ")
                if args.dry_run:
                    icon_uploaded_info = {"url": f"dry://icon/{ic_hash}", "sizeBytes": ic_info["size_bytes"]}
                    ic_mp4.unlink(missing_ok=True)
                    icon_added_here = True
                    break
                try:
                    up_ic = GitHubMediaStorage.upload_file(ic_mp4, bucket="icons", generate_preview=False)
                    if up_ic and up_ic.get("directUrl"):
                        icon_uploaded_info = {"url": up_ic["directUrl"], "sizeBytes": ic_info["size_bytes"]}
                        uploaded_urls.add(ic_url)
                        added_icons += 1
                        icon_added_here = True
                        log_data["stats"]["hevc_icons_added"] += 1
                        log_data["stats"]["raw_bytes_total"] += ic_info.get("raw_bytes", 0)
                        log_data["stats"]["hevc_bytes_total"] += ic_info.get("size_bytes", 0)
                        break
                except Exception as e:
                    print(f"  [!] Ошибка загрузки иконки: {e}")
                finally:
                    ic_mp4.unlink(missing_ok=True)

        if not bg_candidates and not icon_uploaded_info:
            if client.had_network_error:
                print("  [!] Сетевая ошибка, оставляю на повтор.")
            else:
                print("  [-] Нет анимированных обложек.")
                no_anim_keys.add(key)
                log_data["no_animated_keys"] = sorted(no_anim_keys)
                save_ports_log(log_data)
            continue

        game_bg_added = 0
        for _, score, kind_lbl, bg_item in bg_candidates:
            if game_bg_added >= args.max_per_game:
                break
            art_url = bg_item["url"]
            var_id = "sgdb_" + hashlib.md5(art_url.encode()).hexdigest()[:10]
            out_mp4 = STAGE_DIR / f"port_{var_id}.mp4"
            author_name = (bg_item.get("author") or {}).get("name") or "SteamGridDB"
            print(f"  -> Конвертация {kind_lbl} ({bg_item.get('width')}x{bg_item.get('height')}, score={score}) в 720p HEVC...")
            info = client.download_and_convert_hevc(art_url, out_mp4, max_duration_sec=20.0, codec="hevc", crf=21)
            if not info:
                continue
            raw_kb = info.get("raw_bytes", 0) // 1024
            out_kb = info.get("size_bytes", 0) // 1024
            print(f"     [HEVC 720p] {raw_kb} КБ -> {out_kb} КБ")

            if args.dry_run:
                out_mp4.unlink(missing_ok=True)
                game_bg_added += 1
                added_bg += 1
                continue

            try:
                up_res = GitHubMediaStorage.upload_file(out_mp4, bucket="main", generate_preview=True)
                direct_url = up_res.get("directUrl", "")
                preview_url = up_res.get("previewUrl", "")
                if not direct_url:
                    continue
            except Exception as e:
                print(f"  [!] Ошибка загрузки фона: {e}")
                continue
            finally:
                out_mp4.unlink(missing_ok=True)

            if target_tid not in games_by_tid:
                new_game = {
                    "titleId": target_tid,
                    "title": sgdb_name,
                    "publisher": platform,
                    "variants": [],
                }
                games_list.append(new_game)
                games_by_tid[target_tid] = new_game
                games_by_norm[norm_title(sgdb_name)] = new_game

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
                "notes": f"{platform} HEVC (hvc1) из SteamGridDB {kind_lbl} ({raw_kb}КБ -> {out_kb}КБ)",
            }
            if icon_uploaded_info and game_bg_added == 0:
                variant_entry["hasIcon"] = True
                variant_entry["iconUrl"] = icon_uploaded_info["url"]
                variant_entry["iconSizeBytes"] = icon_uploaded_info["sizeBytes"]
                variant_entry["iconCodec"] = "hevc"
                variant_entry["iconWidth"] = 256
                variant_entry["iconHeight"] = 256
                icon_uploaded_info = None

            g_entry["variants"].insert(0, variant_entry)
            uploaded_urls.add(art_url)
            game_bg_added += 1
            added_bg += 1
            log_data["stats"]["hevc_backgrounds_added"] += 1
            log_data["stats"]["raw_bytes_total"] += info.get("raw_bytes", 0)
            log_data["stats"]["hevc_bytes_total"] += info.get("size_bytes", 0)

        # Если фонов не нашлось, но есть иконка — создаём pure-icon вариант
        if icon_uploaded_info and not args.dry_run:
            if target_tid not in games_by_tid:
                new_game = {
                    "titleId": target_tid,
                    "title": sgdb_name,
                    "publisher": platform,
                    "variants": [],
                }
                games_list.append(new_game)
                games_by_tid[target_tid] = new_game
                games_by_norm[norm_title(sgdb_name)] = new_game
            g_entry = games_by_tid[target_tid]
            if g_entry["variants"] and not g_entry["variants"][0].get("iconUrl"):
                v0 = g_entry["variants"][0]
                v0["hasIcon"] = True
                v0["iconUrl"] = icon_uploaded_info["url"]
                v0["iconSizeBytes"] = icon_uploaded_info["sizeBytes"]
                v0["iconCodec"] = "hevc"
                v0["iconWidth"] = 256
                v0["iconHeight"] = 256
            elif not g_entry["variants"]:
                g_entry["variants"].append({
                    "id": f"icon-sgdb-{sgdb_id}",
                    "name": "4IFIR HQ Video Icon",
                    "style": "4IFIR Video Icon",
                    "version": "1.0",
                    "url": icon_uploaded_info["url"],
                    "previewUrl": "",
                    "sizeBytes": icon_uploaded_info["sizeBytes"],
                    "sha256": "",
                    "durationSec": 6.0,
                    "author": "SGDB/4IFIR",
                    "codec": "hevc",
                    "width": 256,
                    "height": 256,
                    "fps": 30.0,
                    "hasAudio": False,
                    "hasIcon": True,
                    "iconUrl": icon_uploaded_info["url"],
                    "iconSizeBytes": icon_uploaded_info["sizeBytes"],
                    "iconCodec": "hevc",
                    "iconWidth": 256,
                    "iconHeight": 256,
                    "notes": f"{platform} HQ 256x256 HEVC icon",
                })

        if game_bg_added > 0 or icon_added_here:
            processed_keys.add(key)
            log_data["stats"]["games_added_or_enriched"] += 1
            log_data["added_games"].append({
                "platform": platform,
                "title": sgdb_name,
                "titleId": target_tid,
                "bg": game_bg_added,
                "icon": 1 if icon_added_here else 0,
            })
            if not args.dry_run:
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                catalog["updatedAt"] = now_iso
                catalog["lastUpdated"] = now_iso
                catalog["totalGames"] = len(games_list)
                catalog["totalVariants"] = sum(len(g.get("variants", [])) for g in games_list)
                atomic_write_json(CATALOG_PATH, catalog)
                log_data["processed_keys"] = sorted(processed_keys)
                log_data["uploaded_asset_urls"] = sorted(uploaded_urls)
                save_ports_log(log_data)
        elif not client.had_network_error:
            no_anim_keys.add(key)
            log_data["no_animated_keys"] = sorted(no_anim_keys)
            save_ports_log(log_data)

        time.sleep(0.35)

    print("\n" + "=" * 60)
    print(f"[PORTS HEVC ИТОГ] Игр проверено: {checked} | +фонов: {added_bg} | +иконок: {added_icons}")
    st = log_data["stats"]
    if st["hevc_bytes_total"] > 0:
        raw_mb = st["raw_bytes_total"] / (1024 * 1024)
        hevc_mb = st["hevc_bytes_total"] / (1024 * 1024)
        print(f"[ЭКОНОМИЯ] {raw_mb:.1f} МБ -> {hevc_mb:.1f} МБ ({raw_mb / max(0.01, hevc_mb):.1f}x)")
    print("=" * 60)

    if not args.dry_run and (added_bg > 0 or added_icons > 0):
        print("[*] Пересборка catalog.min.json / catalog.min.json.gz / romfs...")
        rebuild_min_catalog()
        if not args.no_push:
            safe_git_push(added_bg, added_icons)


if __name__ == "__main__":
    main()
