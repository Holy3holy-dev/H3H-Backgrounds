"""Удаляет варианты с мёртвыми ссылками Google Drive и обновляет updatedAt каталогов."""
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

for name in ("catalog.json", "catalog_after_dark.json"):
    p = ROOT / "catalog" / "data" / name
    data = json.loads(p.read_text(encoding="utf-8"))
    removed = 0
    for g in data.get("games", []):
        before = len(g.get("variants", []))
        g["variants"] = [
            v for v in g.get("variants", [])
            if "drive.google.com" not in v.get("url", "") and "drive.google.com" not in v.get("iconUrl", "")
        ]
        removed += before - len(g["variants"])
    data["updatedAt"] = now
    data["totalVariants"] = sum(len(g.get("variants", [])) for g in data.get("games", []))
    p.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{name}: удалено вариантов с Google Drive = {removed}, updatedAt = {now}")
