from __future__ import annotations

import csv
import io
import os
import re
from pathlib import Path

import httpx
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import load_dotenv
from app.models import GedMatchHit, GedMatchKit, Space
from app.services.gedmatch_predict import STRONG_CM, gen_tier_class

SNAPSHOT = Path(__file__).resolve().parent.parent / "novogrudok_kits.txt"
POTENTIAL = Path(__file__).resolve().parent.parent / "novogrudok_potential_kits.txt"
PROJECT = Path(__file__).resolve().parent.parent / "novogrudok_project_kits.txt"
SPACE_ID = 1
MAX_SHOWN_GENERATION = 6.0
_KIT = re.compile(r"^[A-Z]{1,3}\d{4,10}$")
_LEADING_NUMBER = re.compile(r"^\s*(\d+(?:[.,]\d+)?)")
_CENTIMORGANS = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:сМ|cM|см)", re.IGNORECASE)


def parse_kit_column(text: str) -> list[str]:
    kits: list[str] = []
    seen: set[str] = set()
    for row in csv.reader(io.StringIO(text.lstrip("\ufeff"))):
        if not row:
            continue
        cell = row[0].strip().upper()
        if "@" in cell or cell in seen or _KIT.fullmatch(cell) is None:
            continue
        seen.add(cell)
        kits.append(cell)
    return kits


def _sheet_url(setting: str) -> str:
    """The CSV address of a Google sheet: a server setting, not part of the public code."""
    load_dotenv(Path(".env"))
    return os.environ.get(setting, "")


def load_column_kits() -> list[str]:
    url = _sheet_url("NOVOGRUDOK_SHEET_CSV")
    if url:
        try:
            with httpx.Client(timeout=4.0, follow_redirects=True) as client:
                response = client.get(url)
                response.raise_for_status()
            kits = parse_kit_column(response.text)
            if kits:
                return kits
        except httpx.HTTPError:
            pass
    if not SNAPSHOT.is_file():
        return []
    return parse_kit_column(SNAPSHOT.read_text(encoding="utf-8"))


def parse_match_cell(text: str) -> tuple[float, float | None] | None:
    raw = (text or "").strip()
    if not raw or raw in {"-", "—", "–", "?"} or set(raw) <= {"-", " "}:
        return None
    found = _LEADING_NUMBER.match(raw)
    if found is None:
        return None
    generation = float(found.group(1).replace(",", "."))
    if generation > MAX_SHOWN_GENERATION:
        return None
    centimorgans = _CENTIMORGANS.search(raw)
    shared = float(centimorgans.group(1).replace(",", ".")) if centimorgans else None
    return generation, shared


def parse_matrix(text: str) -> tuple[list[str], list[tuple[str, str, float, float | None]]]:
    rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    if not rows:
        return [], []
    header_kits: list[str] = []
    columns: dict[str, int] = {}
    for index, cell in enumerate(rows[0]):
        kit = cell.strip().upper()
        if kit in columns or _KIT.fullmatch(kit) is None:
            continue
        columns[kit] = index
        header_kits.append(kit)
    kits = list(header_kits)
    seen = set(kits)
    matches: dict[tuple[str, str], tuple[float, float | None, str, str]] = {}
    for row in rows[1:]:
        if len(row) < 2:
            continue
        source = row[1].strip().upper()
        if _KIT.fullmatch(source) is None:
            continue
        if source not in seen:
            seen.add(source)
            kits.append(source)
        for match, index in columns.items():
            if match == source or index >= len(row):
                continue
            parsed = parse_match_cell(row[index])
            if parsed is None:
                continue
            generation, shared = parsed
            pair = (source, match) if source < match else (match, source)
            current = matches.get(pair)
            candidate = (generation, -(shared or 0.0), source, match)
            if current is None or candidate < (current[0], -(current[1] or 0.0), current[2], current[3]):
                matches[pair] = (generation, shared, source, match)
    return kits, [
        (source, match, generation, shared)
        for generation, shared, source, match in matches.values()
    ]


def load_matrix() -> tuple[list[str], list[tuple[str, str, float, float | None]]]:
    url = _sheet_url("NOVOGRUDOK_MATRIX_CSV")
    if not url:
        return [], []
    try:
        with httpx.Client(timeout=8.0, follow_redirects=True) as client:
            response = client.get(url)
            response.raise_for_status()
        return parse_matrix(response.text)
    except httpx.HTTPError:
        return [], []


def load_potential_kits() -> list[str]:
    if not POTENTIAL.is_file():
        return []
    project = set(load_project_kits())
    return [kit for kit in parse_kit_column(POTENTIAL.read_text(encoding="utf-8")) if kit not in project]


def load_project_kits() -> list[str]:
    if not PROJECT.is_file():
        return []
    return parse_kit_column(PROJECT.read_text(encoding="utf-8"))


SAME_PERSON_CM = 3000.0


def append_potential_kits(db: Session, grid: dict, potential: list[str]) -> None:
    """Place strongly linked kits into clusters, keep the rest below, and merge repeat uploads."""
    official_rows = list(grid["rows"])
    for row in official_rows:
        row["potential"] = False
        row["kits"] = [row["kit"]]
    official = [row["kit"] for row in official_rows]
    official_set = set(official)
    label_of = {row["kit"]: row["cluster_label"] for row in official_rows}
    hue_of = {row["cluster_label"]: row["hue"] for row in official_rows}
    members: dict[str, list[str]] = {}
    for row in official_rows:
        members.setdefault(row["cluster_label"], []).append(row["kit"])

    placed = _kits_tied_to_clusters(db, official_set, label_of)
    extra = [kit for kit in potential if kit not in official_set]
    for kit in placed:
        if kit not in official_set and kit not in extra:
            extra.append(kit)
    shown = official + extra
    groups = _same_person_groups(db, shown)
    group_of = {kit: group for group in groups for kit in group}

    potential_order = [kit for kit in extra]
    placed_groups: dict[str, list[list[str]]] = {label: [] for label in members}
    bottom: list[list[str]] = []
    seen_groups: set[tuple[str, ...]] = set()
    for kit in potential_order:
        group = group_of.get(kit, (kit,))
        if group in seen_groups or any(item in official_set for item in group):
            continue
        seen_groups.add(group)
        label = _group_cluster(group, placed)
        if label:
            placed_groups[label].append(list(group))
        else:
            bottom.append(list(group))

    rows: list[dict] = []
    emitted: set[tuple[str, ...]] = set()
    previous_label = None
    for row in official_rows:
        group = group_of.get(row["kit"], (row["kit"],))
        if group in emitted:
            continue
        emitted.add(group)
        label = row["cluster_label"]
        if previous_label is not None and label != previous_label:
            rows.extend(_cluster_rows(placed_groups.get(previous_label, []), previous_label, hue_of))
        rows.append(_official_group_row(row, group, official_set, group_start=previous_label is not None and label != previous_label))
        previous_label = label
    if previous_label is not None:
        rows.extend(_cluster_rows(placed_groups.get(previous_label, []), previous_label, hue_of))
    for index, group in enumerate(bottom):
        rows.append(
            {
                "kit": group[0],
                "kits": group,
                "name": "",
                "cluster_label": "",
                "hue": "",
                "group_start": index == 0,
                "potential": True,
                "cells": [],
            }
        )

    _fill_group_cells(db, rows)
    grid["rows"] = rows
    grid["kits"] = [row["kit"] for row in rows]


def _kits_tied_to_clusters(
    db: Session,
    official: set[str],
    label_of: dict[str, str],
) -> dict[str, str]:
    """Kits with a strong match to at least two members of one official cluster."""
    if not official:
        return {}
    best: dict[tuple[str, str], float] = {}
    hits = db.execute(
        select(GedMatchHit.source_kit, GedMatchHit.match_kit, GedMatchHit.total_cm).where(
            GedMatchHit.space_id == SPACE_ID,
            or_(GedMatchHit.source_kit.in_(official), GedMatchHit.match_kit.in_(official)),
        )
    )
    for source, match, cm in hits:
        if cm is None or source == match:
            continue
        if source in official and match not in official:
            key = (match, source)
        elif match in official and source not in official:
            key = (source, match)
        else:
            continue
        best[key] = max(best.get(key, 0.0), cm)

    links: dict[str, dict[str, list[float]]] = {}
    for (kit, official_kit), cm in best.items():
        if cm < STRONG_CM:
            continue
        links.setdefault(kit, {}).setdefault(label_of[official_kit], []).append(cm)

    placed: dict[str, str] = {}
    for kit, by_cluster in links.items():
        strong = {label: cms for label, cms in by_cluster.items() if len(cms) >= 2}
        if not strong:
            continue
        placed[kit] = max(
            strong,
            key=lambda label: (len(strong[label]), max(strong[label]), -int(label)),
        )
    return placed


def _same_person_groups(db: Session, kits: list[str]) -> list[tuple[str, ...]]:
    """Repeat uploads of one person: generation 0 and a near-full match."""
    parent = {kit: kit for kit in kits}

    def find(kit: str) -> str:
        while parent[kit] != kit:
            parent[kit] = parent[parent[kit]]
            kit = parent[kit]
        return kit

    if kits:
        hits = db.execute(
            select(GedMatchHit.source_kit, GedMatchHit.match_kit, GedMatchHit.total_cm, GedMatchHit.generations).where(
                GedMatchHit.space_id == SPACE_ID,
                GedMatchHit.generations == 0,
                GedMatchHit.total_cm >= SAME_PERSON_CM,
                GedMatchHit.source_kit.in_(kits),
                GedMatchHit.match_kit.in_(kits),
            )
        )
        for source, match, _cm, _gen in hits:
            if source == match or source not in parent or match not in parent:
                continue
            parent[find(source)] = find(match)

    grouped: dict[str, list[str]] = {}
    for kit in kits:
        grouped.setdefault(find(kit), []).append(kit)
    order = {kit: index for index, kit in enumerate(kits)}
    groups = []
    for members in grouped.values():
        members.sort(key=lambda kit: order[kit])
        groups.append(tuple(members))
    return groups


def _group_cluster(group: tuple[str, ...] | list[str], placed: dict[str, str]) -> str:
    labels = [placed[kit] for kit in group if kit in placed]
    if not labels:
        return ""
    return max(set(labels), key=labels.count)


def _official_group_row(row: dict, group: tuple[str, ...], official: set[str], *, group_start: bool) -> dict:
    kits = [kit for kit in group if kit in official] + [kit for kit in group if kit not in official]
    return {
        "kit": kits[0],
        "kits": kits,
        "name": row["name"],
        "cluster_label": row["cluster_label"],
        "hue": row["hue"],
        "group_start": group_start,
        "potential": False,
        "cells": [],
    }


def _cluster_rows(groups: list[list[str]], label: str, hue_of: dict[str, str]) -> list[dict]:
    rows = []
    for group in groups:
        rows.append(
            {
                "kit": group[0],
                "kits": group,
                "name": "",
                "cluster_label": label,
                "hue": hue_of.get(label, ""),
                "group_start": False,
                "potential": True,
                "cells": [],
            }
        )
    return rows


def _fill_group_cells(db: Session, rows: list[dict]) -> None:
    kits = [kit for row in rows for kit in row["kits"]]
    directed: dict[tuple[str, str], tuple[float | None, float | None]] = {}
    if kits:
        hits = db.execute(
            select(
                GedMatchHit.source_kit,
                GedMatchHit.match_kit,
                GedMatchHit.total_cm,
                GedMatchHit.generations,
            ).where(
                GedMatchHit.space_id == SPACE_ID,
                GedMatchHit.source_kit.in_(kits),
                GedMatchHit.match_kit.in_(kits),
            )
        )
        for source, match, cm, gen in hits:
            directed[(source, match)] = (gen, cm)

    def best_hit(sources: list[str], matches: list[str]):
        best = None
        for source in sources:
            for match in matches:
                found = directed.get((source, match))
                if found is None:
                    continue
                gen, cm = found
                rank = (gen is None, gen if gen is not None else 99.0, -(cm or 0.0))
                if best is None or rank < best[0]:
                    best = (rank, source, match, gen, cm)
        return best

    def chosen(left: list[str], right: list[str]) -> dict:
        best = best_hit(left, right) or best_hit(right, left)
        if best is None:
            return {"css": "", "href": "", "gen": None, "cm": None, "known": False, "source": "", "match": ""}
        return {
            "css": gen_tier_class(best[3]) or "",
            "href": "",
            "gen": best[3],
            "cm": best[4],
            "known": True,
            "source": best[1],
            "match": best[2],
        }

    for row in rows:
        cells = []
        for other in rows:
            if row["kit"] == other["kit"]:
                cells.append(
                    {
                        "css": "gedmatch-matrix-self",
                        "href": "",
                        "gen": None,
                        "cm": None,
                        "known": False,
                        "source": "",
                        "match": "",
                    }
                )
                continue
            cells.append(chosen(row["kits"], other["kits"]))
        row["cells"] = cells


def merge_kits(column_kits: list[str], sheet_kits: list[str]) -> list[str]:
    kits = list(column_kits)
    seen = set(kits)
    for kit in sheet_kits:
        if kit not in seen:
            seen.add(kit)
            kits.append(kit)
    return kits


def add_missing_matches(
    db: Session,
    matches: list[tuple[str, str, float, float | None]],
) -> int:
    if not matches or db.get(Space, SPACE_ID) is None:
        return 0
    involved = {kit for source, match, _generation, _shared in matches for kit in (source, match)}
    stored = db.execute(
        select(GedMatchHit.source_kit, GedMatchHit.match_kit).where(
            GedMatchHit.space_id == SPACE_ID,
            GedMatchHit.source_kit.in_(involved),
            GedMatchHit.match_kit.in_(involved),
        )
    ).all()
    known = {(left, right) if left < right else (right, left) for left, right in stored}
    added = 0
    for source, match, generation, shared in matches:
        if generation > MAX_SHOWN_GENERATION:
            continue
        pair = (source, match) if source < match else (match, source)
        if pair in known:
            continue
        db.add(
            GedMatchHit(
                space_id=SPACE_ID,
                source_kit=source,
                match_kit=match,
                total_cm=shared,
                generations=generation,
            )
        )
        known.add(pair)
        added += 1
    if added:
        db.commit()
    return added


def generation_band(generations: float | None) -> str:
    if generations is None or generations > MAX_SHOWN_GENERATION:
        return ""
    if generations < 2:
        return "novogrudok-band-1"
    if generations < 3:
        return "novogrudok-band-2"
    if generations < 4:
        return "novogrudok-band-3"
    if generations < 5:
        return "novogrudok-band-4"
    if generations < 6:
        return "novogrudok-band-5"
    return "novogrudok-band-6"


def saved_page_count(db: Session, space_id: int, kits: list[str]) -> int:
    if not kits:
        return 0
    found = set(
        db.scalars(
            select(GedMatchHit.source_kit)
            .where(GedMatchHit.space_id == space_id, GedMatchHit.source_kit.in_(kits))
            .distinct()
        )
    )
    found.update(
        db.scalars(
            select(GedMatchKit.source_kit).where(
                GedMatchKit.space_id == space_id,
                GedMatchKit.source_kit.in_(kits),
            )
        )
    )
    return len(found)
