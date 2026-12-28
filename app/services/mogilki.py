from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2] / "maps" / "cemeteries"
BUNDLE_PATH = ROOT / "burials.json"
MAP_PATH = ROOT / "data.js"
PAGE_SIZE = 20
_FOLD_DROP = re.compile(r"[^0-9a-zа-я]+")

_bundle: dict | None = None
_map: dict | None = None


def load_bundle() -> dict:
    global _bundle
    if _bundle is None:
        _bundle = json.loads(BUNDLE_PATH.read_text(encoding="utf-8"))
    return _bundle


def load_map() -> dict:
    global _map
    if _map is None:
        raw = MAP_PATH.read_text(encoding="utf-8")
        _map = json.loads(raw[len("window.CEMETERY_MAP=") : -2])
    return _map


def fold(value: str) -> str:
    text = (value or "").lower().replace("ё", "е").replace("і", "и").replace("ў", "у")
    return _FOLD_DROP.sub("", text)


def parse_year(raw: str) -> tuple[int | None, bool]:
    text = (raw or "").strip()
    if not text:
        return None, True
    if not re.fullmatch(r"\d{4}", text):
        return None, False
    return int(text), True


def search_burials(cemetery: str, surname: str, year: int | None) -> list[dict]:
    bundle = load_bundle()
    names = {row["id"]: row["name"] for row in bundle.get("cemeteries") or []}
    cemetery_query = fold(cemetery)
    surname_query = fold(surname)
    rows = []
    for row in bundle.get("burials") or []:
        name = names.get(row.get("c"), "")
        if cemetery_query and cemetery_query not in fold(name):
            continue
        surname_text = fold(" ".join(part for part in (row.get("s"), row.get("note")) if part))
        if surname_query and surname_query not in surname_text:
            continue
        if year is not None and row.get("by") != year and row.get("dy") != year:
            continue
        rows.append(row)
    return rows


def person_text(row: dict, cemetery_name: str) -> str:
    name = " ".join(part for part in (row.get("s"), row.get("g"), row.get("p")) if part) or "без імя"
    dates = []
    if row.get("b"):
        dates.append("нар. " + row["b"])
    if row.get("d"):
        dates.append("пам. " + row["d"])
    place = []
    if row.get("sec"):
        place.append("сектар " + row["sec"])
    if row.get("rw"):
        place.append("рад " + row["rw"])
    if row.get("pl"):
        place.append("месца " + row["pl"])
    bits = [name]
    if dates:
        bits.append(", ".join(dates))
    bits.append(cemetery_name)
    if place:
        bits.append(", ".join(place))
    if row.get("note"):
        bits.append(row["note"])
    return ", ".join(bits)


def listed_people(rows: list[dict]) -> list[dict]:
    names = {row["id"]: row["name"] for row in load_bundle().get("cemeteries") or []}
    listed = []
    for row in rows:
        listed.append(
            {
                "text": person_text(row, names.get(row.get("c"), "")),
                "url": row.get("url") or "",
            }
        )
    return listed
