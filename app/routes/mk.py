"""«Сем’і паводле запісаў МК»: families from parish books, grouped by settlement.

The pages are public and in Belarusian. Data in app/mk_data is generated from
the research workbook and holds no links to Google Docs.
"""

from __future__ import annotations

import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

from app.templating import render

DATA_DIR = Path(__file__).resolve().parents[1] / "mk_data"
SLUG = re.compile(r"[a-z0-9-]+")
COLUMNS = {
    "0": "Вёска",
    "2": "Кніга / парафія",
    "3": "Роля",
    "4": "Імя",
    "5": "Прозвішча",
    "6": "Прозвішча ў індэксе",
    "7": "Зверка прозвішча",
    "8": "Нараджэнне / хрышчэнне",
    "9": "Шлюб",
    "10": "Смерць",
    "11": "Узрост",
    "12": "Сваяцтва і сувязі",
    "13": "Хросныя / сведкі",
    "14": "Звязаныя сем’і (паводле хросных і сведак)",
    "15": "Заўвагі",
    "16": "З запісу пра смерць",
}
SCANS = {"17": "нараджэнне", "18": "шлюб", "19": "смерць"}
LONG = {"12", "13", "14", "15", "16"}
SURNAME_INDEX_FROM = 10

router = APIRouter()


def _folded(text: str) -> str:
    text = text.replace("ł", "l").replace("Ł", "L")
    plain = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in plain if not unicodedata.combining(ch)).casefold()


def _text(row: dict, column: str) -> str:
    cell = row.get(column)
    return "".join(piece for piece, _ in cell["t"]) if cell else ""


@lru_cache(maxsize=1)
def _index() -> dict:
    data = json.loads((DATA_DIR / "index.json").read_text(encoding="utf-8"))
    groups: dict[str, list] = {}
    for place in sorted(data["places"], key=lambda item: _folded(item["hist"])):
        first = next((ch for ch in _folded(place["hist"]) if ch.isalpha()), "…")
        groups.setdefault(first.upper(), []).append(place)
    data["letters"] = list(groups.items())
    data["mentioned"].sort(key=lambda item: _folded(item["hist"]))
    return data


def _family(group: dict, hist: str) -> dict:
    head, rows = group["head"], group["rows"]
    every = rows + ([head] if head else [])
    columns = [key for key in COLUMNS if any(key in row for row in rows)]
    books = {_text(row, "2") for row in every} - {""}
    if len(books) <= 1 and "2" in columns:
        columns.remove("2")
    if "0" in columns and {_text(row, "0") for row in rows} <= {hist, ""}:
        columns.remove("0")
    first = head or (rows[0] if rows else {})
    summary = []
    if head:
        for key, label in {**COLUMNS, **{k: f"Скан ({v})" for k, v in SCANS.items()}}.items():
            if key in head and key not in {"0", "2", "3", "4", "5"}:
                summary.append((label, head[key]))
    return {
        "id": group["id"],
        "title": group.get("title", ""),
        "origin": group.get("origin"),
        "name": _text(head, "4") if head else "",
        "surname": _text(first, "5"),
        "book": ", ".join(sorted(books)) if len(books) <= 1 else "",
        "summary": summary,
        "columns": [(key, COLUMNS[key], key in LONG) for key in columns],
        "scans": any(key in row for row in rows for key in SCANS),
        "rows": rows,
    }


@lru_cache(maxsize=48)
def _place(slug: str) -> dict:
    data = json.loads((DATA_DIR / "places" / f"{slug}.json").read_text(encoding="utf-8"))
    anchors: set[str] = set()
    surnames: dict[str, str] = {}
    for block in data["blocks"]:
        families = []
        for group in block["groups"]:
            family = _family(group, data["hist"])
            number = family["id"]
            family["anchor"] = number if number and number not in anchors else ""
            anchors.add(number)
            # Initials and bare question marks are not surnames worth listing.
            if family["anchor"] and sum(ch.isalpha() for ch in family["surname"]) > 1:
                surnames.setdefault(family["surname"], number)
            families.append(family)
        block["families"] = families
    listed = len(anchors - {""}) >= SURNAME_INDEX_FROM
    data["surnames"] = sorted(surnames.items(), key=lambda item: _folded(item[0])) if listed else []
    return data


@router.get("/mk")
def mk_index(request: Request):
    return render(request, "mk_index.html", section="mk", mk=_index())


@router.get("/mk/{slug}")
def mk_place(request: Request, slug: str):
    if not SLUG.fullmatch(slug) or not (DATA_DIR / "places" / f"{slug}.json").is_file():
        raise HTTPException(status_code=404, detail="Населены пункт не знойдзены.")
    return render(request, "mk_place.html", section="mk", place=_place(slug), scans=SCANS)
