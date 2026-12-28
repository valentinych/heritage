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


def _summary(head: dict) -> list:
    labels = {**COLUMNS, **{key: f"Скан ({kind})" for key, kind in SCANS.items()}}
    return [(label, head[key]) for key, label in labels.items()
            if key in head and key not in {"0", "2", "3", "4", "5"}]


def _kin(number: str) -> dict:
    """One kin: parents and children with families of their own, generation by generation."""
    kin = json.loads((DATA_DIR / "kins" / f"{number}.json").read_text(encoding="utf-8"))
    people = [line for line in kin["lines"] if line["t"] == "p"]
    used = {key for line in people for key in line["cells"]}
    books = {cell["t"][0][0] for line in people for cell in line["cells"].get("2", [])}
    books |= {_text(line["head"], "2") for line in kin["lines"] if line["t"] == "f"} - {""}
    if len(books) <= 1:
        used.discard("2")
    villages = {line["village"] for line in kin["lines"] if line["t"] == "f"}
    if {cell["t"][0][0] for line in people for cell in line["cells"].get("0", [])} <= villages:
        used.discard("0")
    kin["columns"] = [(key, COLUMNS[key], key in LONG) for key in COLUMNS if key in used]
    kin["scans"] = bool(used & set(SCANS))
    for line in kin["lines"]:
        if line["t"] == "f":
            line["summary"] = _summary(line["head"])
    return kin


def _keep_on_page(node, anchors: set[str]) -> None:
    """Point a link to a family that this very page shows at the page itself."""
    if isinstance(node, dict):
        node = list(node.values())
    if not isinstance(node, (list, tuple)):
        return
    if len(node) == 2 and all(isinstance(item, str) for item in node) and node[1].startswith("/mk/"):
        number = node[1].partition("#")[2]
        if number in anchors:
            node[1] = f"#{number}"
        return
    for item in node:
        _keep_on_page(item, anchors)


@lru_cache(maxsize=48)
def _place(slug: str) -> dict:
    data = json.loads((DATA_DIR / "places" / f"{slug}.json").read_text(encoding="utf-8"))
    anchors: set[str] = set()
    surnames: dict[str, str] = {}
    data["kins"] = [_kin(number) for number in data.get("kins", [])]
    for kin in data["kins"]:
        for line in kin["lines"]:
            if line["t"] != "f":
                continue
            line["anchor"] = line["id"] not in anchors
            anchors.add(line["id"])
            if sum(ch.isalpha() for ch in line["surname"]) > 1:
                surnames.setdefault(line["surname"], line["id"])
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
    _keep_on_page(data["blocks"], anchors)
    _keep_on_page(data["kins"], anchors)
    listed = len(anchors - {""}) >= SURNAME_INDEX_FROM
    data["surnames"] = sorted(surnames.items(), key=lambda item: _folded(item[0])) if listed else []
    return data


# Surname pages open families at once when there are only a few of them.
OPEN_UP_TO = 8


def _read(name: str):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _surnames() -> dict:
    items = sorted(_read("surnames.json"), key=lambda item: (_folded(item["name"]), item["name"]))
    letters: dict[str, list] = {}
    for item in items:
        first = next((ch for ch in _folded(item["name"]) if ch.isalpha()), "…")
        letters.setdefault(first.upper(), []).append(item)
    return {"letters": list(letters.items()), "count": len(items)}


@lru_cache(maxsize=1)
def _surname_units() -> dict:
    return _read("surname_units.json")


@lru_cache(maxsize=1)
def _places() -> dict:
    return {item["slug"]: item["hist"] for item in _read("index.json")["places"]}


@lru_cache(maxsize=512)
def _groups(slug: str) -> dict:
    """The families of one village page by number, as stored: never change them."""
    found: dict[str, dict] = {}
    for block in _read(f"places/{slug}.json")["blocks"]:
        for group in block["groups"]:
            if not group["id"]:
                continue
            one = found.setdefault(group["id"], {"id": group["id"], "head": None, "rows": [], "origin": None})
            one["head"] = one["head"] or group["head"]
            one["rows"] = one["rows"] + group["rows"]
            one["origin"] = one["origin"] or group.get("origin")
    return found


def _absolute(record: dict, home: str) -> dict:
    """A copy of a record whose links within its village page work from anywhere."""
    return {key: {**cell, "t": [[text, f"/mk/{home}{href}" if href and href.startswith("#") else href]
                                for text, href in cell["t"]]}
            for key, cell in record.items()}


def _village(slug: str, number: str) -> list:
    return [_places().get(slug) or "Вёска не пазначана", f"/mk/{slug}#{number}"]


def _surname(slug: str) -> dict:
    entry = _surname_units()[slug]
    wanted = re.compile(r"\b(?:" + "|".join(map(re.escape, entry["words"])) + r")\b")
    units = []
    for item in entry["units"]:
        number = item["id"]
        unit = {"hits": item["hits"], "member": item["member"], "kin": None, "family": None}
        if item["kin"]:
            kin = _kin(number)
            villages: dict[str, list] = {}
            for line in kin["lines"]:
                if line["t"] == "f":
                    line["anchor"] = True
                    villages.setdefault(line["home"], _village(line["home"], line["id"]))
                    continue
                written = [surname for _, surname in line["names"]]
                written += [text for cell in line["cells"].get("13", []) for text, _ in cell["t"]]
                line["hit"] = bool(wanted.search(" ".join(written)))
            # The surname of this page leads the kin's title.
            kin["surnames"].sort(key=lambda surname: not wanted.search(surname))
            unit["kin"] = kin
            unit["villages"] = list(villages.values())
        else:
            home = item["home"]
            group = _groups(home)[number]
            group = {"id": number, "origin": group["origin"],
                     "head": _absolute(group["head"], home) if group["head"] else None,
                     "rows": [_absolute(row, home) for row in group["rows"]]}
            family = _family(group, _places().get(home, ""))
            family["marks"] = [bool(wanted.search(_text(row, "5") + " " + _text(row, "13")))
                               for row in family["rows"]]
            unit["family"] = family
            unit["villages"] = [_village(home, number)]
        units.append(unit)
    return {
        "name": entry["name"],
        "forms": entry["forms"],
        "kins": sum(1 for unit in units if unit["kin"]),
        "families": sum(1 for unit in units if unit["family"]),
        "open": len(units) <= OPEN_UP_TO,
        "parts": [("Прозвішча ў родзе або сям’і", [u for u in units if u["member"]]),
                  ("Толькі сярод хросных і сведак", [u for u in units if not u["member"]])],
    }


@router.get("/mk")
def mk_index(request: Request):
    return render(request, "mk_index.html", section="mk", mk=_index())


@router.get("/mk/prozvishchy")
def mk_surnames(request: Request):
    return render(request, "mk_surnames.html", section="mk", surnames=_surnames())


@router.get("/mk/prozvishchy/{slug}")
def mk_surname(request: Request, slug: str):
    if slug not in _surname_units():
        raise HTTPException(status_code=404, detail="Прозвішча не знойдзена.")
    return render(request, "mk_surname.html", section="mk", surname=_surname(slug), scans=SCANS)


@router.get("/mk/{slug}")
def mk_place(request: Request, slug: str):
    if not SLUG.fullmatch(slug) or not (DATA_DIR / "places" / f"{slug}.json").is_file():
        raise HTTPException(status_code=404, detail="Населены пункт не знойдзены.")
    return render(request, "mk_place.html", section="mk", place=_place(slug), scans=SCANS)
