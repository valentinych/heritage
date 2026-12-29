from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from markupsafe import Markup, escape
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.deps import can_edit_kinship, get_db, load_session
from app.models import GedMatchHit, GedMatchKinship, Space, User
from app.services.gedmatch_cluster_tree import scheme_for_rows
from app.services.gedmatch_predict import (
    PARENT_LABEL,
    RANGES,
    apply_manual,
    cluster_match,
    cluster_matrix,
    forecast_for_pair,
    kinship_form_options,
    measures_from_directed,
    store_kinship_choice,
)
from app.services.novogrudok import (
    SPACE_ID,
    add_missing_matches,
    append_potential_kits,
    generation_band,
    load_column_kits,
    load_matrix,
    load_potential_kits,
    load_project_kits,
    merge_kits,
    saved_page_count,
)
from app.templating import TEMPLATES, pop_flash, redirect, render
from app.util import utcnow

log = logging.getLogger(__name__)
router = APIRouter()

_INPUT_TTL = 600.0
_PAGE_CACHE_VERSION = "be-1"
_inputs_lock = threading.Lock()
_build_lock = threading.Lock()
_inputs: dict[str, tuple[list[str], list, list[str]]] = {}
_pages: dict[tuple[str, str], tuple[tuple, str]] = {}
_contexts: dict[str, tuple[tuple, dict]] = {}


def _mirror_one_direction(grid: dict) -> None:
    """Show a match saved on only one page in both matrix cells."""
    by_kit = {row["kit"]: row for row in grid["rows"]}
    index = {kit: position for position, kit in enumerate(grid["kits"])}
    for row in grid["rows"]:
        kit = row["kit"]
        for other, cell in zip(grid["kits"], row["cells"]):
            if cell["known"] or kit == other:
                continue
            opposite = by_kit[other]["cells"][index[kit]]
            if not opposite["known"]:
                continue
            cell["css"] = opposite["css"]
            cell["gen"] = opposite["gen"]
            cell["cm"] = opposite["cm"]
            cell["known"] = True
            if opposite.get("source") and opposite.get("match"):
                cell["source"] = opposite["match"]
                cell["match"] = opposite["source"]


def _keep_through_sixth(grid: dict) -> None:
    """The public matrix stops at generation 6. Closer matches are greener, 3–4 yellow, 5–6 pale red."""
    for row in grid["rows"]:
        for cell in row["cells"]:
            if not cell["known"]:
                continue
            band = generation_band(cell["gen"])
            if not band:
                cell["css"] = ""
                cell["gen"] = None
                cell["cm"] = None
                cell["known"] = False
                continue
            cell["css"] = f"{cell['css']} {band}".strip()


def _public_match_links(grid: dict) -> None:
    for row, other_row in ((row, other) for row in grid["rows"] for other in grid["rows"]):
        cell = row["cells"][grid["kits"].index(other_row["kit"])]
        if not cell["known"]:
            continue
        if len(row["kits"]) == 1 and len(other_row["kits"]) == 1:
            source, match = row["kit"], other_row["kit"]
        else:
            source = cell.get("source") or row["kit"]
            match = cell.get("match") or other_row["kit"]
        cell["href"] = f"/novogrudok/{quote(source, safe='')}/{quote(match, safe='')}"


def _page_inputs(data_dir: str, *, refresh: bool = False) -> tuple[list[str], list, list[str]]:
    with _inputs_lock:
        hit = _inputs.get(data_dir)
        if not refresh and hit is not None:
            return hit
    sheet_kits, matches = load_matrix()
    kits = merge_kits(merge_kits(load_column_kits(), sheet_kits), load_project_kits())
    potential = load_potential_kits()
    with _inputs_lock:
        _inputs[data_dir] = (kits, matches, potential)
    return kits, matches, potential


def _hit_stamp(db: Session) -> tuple[int, int]:
    row = db.execute(
        select(func.max(GedMatchHit.id), func.count()).where(GedMatchHit.space_id == SPACE_ID)
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


def _cache_dir(data_dir: Path) -> Path:
    path = data_dir / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _render_public(context: dict) -> str:
    payload = {
        "user": None,
        "spaces": [],
        "space": None,
        "section": "novogrudok",
        "error": None,
        "flashes": [],
        **context,
    }
    return TEMPLATES.env.get_template("novogrudok.html").render(payload)


def _build_pages(db: Session, data_dir: Path, *, refresh: bool = False) -> tuple[tuple, str, str]:
    kits, matches, potential = _page_inputs(str(data_dir), refresh=refresh)
    add_missing_matches(db, matches)
    grid = cluster_matrix(db, SPACE_ID, kits, linked=False, cell_color="gen")
    append_potential_kits(db, grid, potential)
    _mirror_one_direction(grid)
    _keep_through_sixth(grid)
    _public_match_links(grid)
    space = db.get(Space, SPACE_ID)
    scheme = scheme_for_rows(
        db,
        SPACE_ID,
        [row for row in grid["rows"] if not row["potential"]],
        space.cluster_self if space is not None else "",
        link_people=False,
    )
    context = {
        "rows": grid["rows"],
        "cluster_count": grid["cluster_count"],
        "kit_count": grid["kit_count"],
        "saved_count": saved_page_count(db, SPACE_ID, kits),
        "potential_count": sum(len(row["kits"]) for row in grid["rows"] if row["potential"]),
        "scheme": scheme,
        "mine": False,
        "mine_kit": "",
        "mine_missing": False,
    }
    stamp = (tuple(kits), tuple(potential), *_hit_stamp(db), _PAGE_CACHE_VERSION)
    _contexts[str(data_dir)] = (stamp, context)
    return stamp, _render_public({**context, "show_cm": False}), _render_public({**context, "show_cm": True})


def _write_atomic(path: Path, text: str) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _store_pages(data_dir: Path, stamp: tuple, gen_html: str, cm_html: str) -> None:
    folder = _cache_dir(data_dir)
    _write_atomic(folder / "novogrudok-gen.html", gen_html)
    _write_atomic(folder / "novogrudok-cm.html", cm_html)
    _write_atomic(folder / "novogrudok.stamp", json.dumps(stamp, ensure_ascii=False))
    key = str(data_dir)
    _pages[(key, "gen")] = (stamp, gen_html)
    _pages[(key, "cm")] = (stamp, cm_html)


def _load_disk(data_dir: Path, stamp: tuple, mode: str) -> str | None:
    folder = data_dir / "cache"
    stamp_path = folder / "novogrudok.stamp"
    html_path = folder / f"novogrudok-{mode}.html"
    if not stamp_path.is_file() or not html_path.is_file():
        return None
    try:
        saved = json.loads(stamp_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if tuple(_plain(saved)) != stamp:
        return None
    return html_path.read_text(encoding="utf-8")


def _plain(value):
    if isinstance(value, list):
        return tuple(_plain(item) for item in value)
    return value


def cached_novogrudok_html(db: Session, data_dir: Path, *, show_cm: bool, refresh: bool = False) -> str:
    mode = "cm" if show_cm else "gen"
    key = (str(data_dir), mode)
    kits, matches, potential = _page_inputs(str(data_dir), refresh=refresh)
    add_missing_matches(db, matches)
    stamp = (tuple(kits), tuple(potential), *_hit_stamp(db), _PAGE_CACHE_VERSION)
    cached = _pages.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    disk = _load_disk(data_dir, stamp, mode)
    if disk is not None:
        _pages[key] = (stamp, disk)
        return disk
    with _build_lock:
        cached = _pages.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        built_stamp, gen_html, cm_html = _build_pages(db, data_dir, refresh=refresh)
        _store_pages(data_dir, built_stamp, gen_html, cm_html)
        return cm_html if show_cm else gen_html


def _flash_html(flashes: list[dict[str, str]]) -> str:
    chunks = []
    for item in flashes:
        role = "alert" if item["kind"] == "error" else "status"
        chunks.append(
            f'<p class="flash flash-{escape(item["kind"])}" role="{role}">{escape(item["message"])}</p>'
        )
    return "\n".join(chunks)


def _replace_block(html: str, name: str, inner: str) -> str:
    start = f"<!--{name}-->"
    end = f"<!--/{name}-->"
    left, rest = html.split(start, 1)
    _, right = rest.split(end, 1)
    return left + start + inner + end + right


def personalize_novogrudok(html: str, user: User | None, flashes: list[dict[str, str]]) -> str:
    if user is not None:
        html = _replace_block(
            html,
            "account-nav",
            '\n      <a href="/account" >Мой акаўнт</a>\n      ',
        )
    if flashes:
        html = _replace_block(html, "flashes", "\n" + _flash_html(flashes) + "\n")
    if user is not None and not (user.email or "").strip():
        html = html.replace(
            '<a class="skip" href="#content">',
            '<a class="skip" href="#content" inert>',
            1,
        )
        html = html.replace('<header class="topbar">', '<header class="topbar" inert>', 1)
        html = html.replace(
            '<main id="content" class="page page-matrix">',
            '<main id="content" class="page page-matrix" inert>',
            1,
        )
        dialog = TEMPLATES.env.get_template("_email_bind.html").render(user=user, flashes=flashes)
        html = html.replace("<!--email-bind-->", dialog, 1)
    return html


def start_novogrudok_cache(app) -> None:
    def loop() -> None:
        refresh = False
        while True:
            db = app.state.session_factory()
            try:
                cached_novogrudok_html(db, app.state.settings.data_dir, show_cm=False, refresh=refresh)
                cached_novogrudok_html(db, app.state.settings.data_dir, show_cm=True)
            except Exception:
                log.exception("Не удалось обновить кеш страницы Новогрудка")
            finally:
                db.close()
            refresh = True
            time.sleep(_INPUT_TTL)

    threading.Thread(target=loop, name="novogrudok-cache", daemon=True).start()


@router.get("/novogrudok")
def novogrudok_page(
    request: Request,
    show: str = "",
    db: Session = Depends(get_db),
):
    html = cached_novogrudok_html(
        db,
        request.app.state.settings.data_dir,
        show_cm=show.strip().lower() == "cm",
    )
    user, spaces = load_session(request, db)
    show_cm = show.strip().lower() == "cm"
    mine = request.query_params.get("mine", "").strip() == "1"
    kit = (user.kit or "").strip().upper() if user is not None else ""
    if mine and kit:
        return _mine_page(request, db, user, spaces, kit, show_cm)
    flashes = pop_flash(request)
    if user is not None or flashes:
        html = personalize_novogrudok(html, user, flashes)
    if kit:
        html = _insert_mine_button(html, show_cm, active=False)
    return HTMLResponse(html)


def _matrix_href(*, show_cm: bool, mine: bool) -> str:
    params = []
    if show_cm:
        params.append("show=cm")
    if mine:
        params.append("mine=1")
    return "/novogrudok" + (("?" + "&".join(params)) if params else "")


def _insert_mine_button(html: str, show_cm: bool, *, active: bool) -> str:
    href = _matrix_href(show_cm=show_cm, mine=not active)
    css = "button-primary is-selected" if active else "button-secondary"
    current = ' aria-current="page"' if active else ""
    button = (
        f'<a class="button {css}" href="{href}"{current}>толькі мае супадзенні</a>'
    )
    return html.replace("<!--mine-nav--><!--/mine-nav-->", f"<!--mine-nav-->{button}<!--/mine-nav-->", 1)


def _page_context(db: Session, data_dir: Path) -> dict:
    kits, matches, potential = _page_inputs(str(data_dir))
    add_missing_matches(db, matches)
    stamp = (tuple(kits), tuple(potential), *_hit_stamp(db), _PAGE_CACHE_VERSION)
    cached = _contexts.get(str(data_dir))
    if cached is not None and cached[0] == stamp:
        return cached[1]
    with _build_lock:
        cached = _contexts.get(str(data_dir))
        if cached is not None and cached[0] == stamp:
            return cached[1]
        built_stamp, gen_html, cm_html = _build_pages(db, data_dir)
        _store_pages(data_dir, built_stamp, gen_html, cm_html)
    return _contexts[str(data_dir)][1]


def _mine_rows(rows: list[dict], kit: str) -> list[dict] | None:
    mine_index = next((index for index, row in enumerate(rows) if kit in row["kits"]), None)
    if mine_index is None:
        return None
    mine = rows[mine_index]
    labels = {mine["cluster_label"]} if mine["cluster_label"] else set()
    keep = []
    for index, row in enumerate(rows):
        if index == mine_index or (row["cluster_label"] and row["cluster_label"] in labels):
            keep.append(index)
        elif mine["cells"][index]["known"]:
            keep.append(index)
    kept = []
    previous = None
    for index in keep:
        row = rows[index]
        cells = []
        for other in keep:
            cells.append(dict(row["cells"][other]))
        label = row["cluster_label"]
        kept.append(
            {
                **row,
                "cells": cells,
                "group_start": previous is not None and label != previous,
            }
        )
        previous = label
    return kept


def _mine_page(request: Request, db: Session, user: User, spaces, kit: str, show_cm: bool):
    context = _page_context(db, request.app.state.settings.data_dir)
    rows = _mine_rows(context["rows"], kit)
    if rows is None:
        return render(
            request,
            "novogrudok.html",
            user=user,
            spaces=spaces,
            section="novogrudok",
            show_cm=show_cm,
            mine=True,
            mine_kit=kit,
            mine_missing=True,
            rows=[],
            cluster_count=0,
            kit_count=context["kit_count"],
            saved_count=context["saved_count"],
            potential_count=0,
            scheme=None,
        )
    space = db.get(Space, SPACE_ID)
    official = [row for row in rows if not row["potential"]]
    scheme = scheme_for_rows(
        db,
        SPACE_ID,
        official,
        space.cluster_self if space is not None else "",
        link_people=False,
    ) if official else None
    labels = {row["cluster_label"] for row in rows if row["cluster_label"]}
    return render(
        request,
        "novogrudok.html",
        user=user,
        spaces=spaces,
        section="novogrudok",
        show_cm=show_cm,
        mine=True,
        mine_kit=kit,
        mine_missing=False,
        rows=rows,
        cluster_count=len(labels),
        kit_count=sum(len(row["kits"]) for row in official),
        saved_count=saved_page_count(db, SPACE_ID, [item for row in official for item in row["kits"]]),
        potential_count=sum(len(row["kits"]) for row in rows if row["potential"]),
        scheme=scheme,
    )


def _clean_kit(value: str) -> str:
    return value.strip().upper()


def _pair_kits(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left < right else (right, left)


def _pair_url(source: str, match: str) -> str:
    if not source or not match:
        return "/novogrudok"
    return f"/novogrudok/{quote(source, safe='')}/{quote(match, safe='')}"


def _parent_band() -> tuple[int, int]:
    for label, low, high in RANGES:
        if label == PARENT_LABEL:
            return low, high
    raise KeyError(PARENT_LABEL)


def _hit_rows(db: Session, *criteria):
    return db.execute(
        select(
            GedMatchHit.source_kit,
            GedMatchHit.match_kit,
            GedMatchHit.total_cm,
            GedMatchHit.generations,
        ).where(GedMatchHit.space_id == SPACE_ID, *criteria)
    ).all()


def _store_hits(directed_cm: dict, directed_gen: dict, rows) -> None:
    for source, match, cm, gen in rows:
        directed_cm[(source, match)] = cm
        directed_gen[(source, match)] = gen


def _parent_partners(directed_cm: dict, origin: str, low: int, high: int) -> set[str]:
    found: set[str] = set()
    for (left, right), cm in directed_cm.items():
        if cm is None or not (low <= cm <= high):
            continue
        if left == origin:
            found.add(right)
        elif right == origin:
            found.add(left)
    return found


def _measures_for_pair(db: Session, source: str, match: str):
    """Pair forecast without reading every hit. A full scan of this public page can exhaust the host."""
    low, high = _parent_band()
    directed_cm: dict[tuple[str, str], float | None] = {}
    directed_gen: dict[tuple[str, str], float | None] = {}
    _store_hits(
        directed_cm,
        directed_gen,
        _hit_rows(
            db,
            or_(
                and_(GedMatchHit.source_kit == source, GedMatchHit.match_kit == match),
                and_(GedMatchHit.source_kit == match, GedMatchHit.match_kit == source),
            ),
        ),
    )
    _store_hits(
        directed_cm,
        directed_gen,
        _hit_rows(
            db,
            and_(GedMatchHit.total_cm >= low, GedMatchHit.total_cm <= high),
            or_(
                GedMatchHit.source_kit.in_((source, match)),
                GedMatchHit.match_kit.in_((source, match)),
            ),
        ),
    )
    for origin in (source, match):
        pals = _parent_partners(directed_cm, origin, low, high)
        if len(pals) < 2:
            continue
        _store_hits(
            directed_cm,
            directed_gen,
            _hit_rows(
                db,
                GedMatchHit.source_kit.in_(pals),
                GedMatchHit.match_kit.in_(pals),
            ),
        )
    return measures_from_directed(directed_cm, directed_gen)


def _find_kinship(db: Session, source: str, match: str) -> GedMatchKinship | None:
    low, high = _pair_kits(source, match)
    return db.scalar(
        select(GedMatchKinship).where(
            GedMatchKinship.space_id == SPACE_ID,
            GedMatchKinship.kit_low == low,
            GedMatchKinship.kit_high == high,
        )
    )


def _known_pair(db: Session, source: str, match: str) -> bool:
    return cluster_match(db, SPACE_ID, source, match) is not None or cluster_match(
        db, SPACE_ID, match, source
    ) is not None


_GEDMATCH_KIT = "https://app.gedmatch.com/OneToManyFreeOriginalResults.php?kit="


def _drop_kit_names(text: str, names: dict[str, str]) -> str:
    """Public pages name a kit by its code. A display name sits in parentheses after that code."""
    cleaned = text
    labeled = sorted({(name or "").strip() for name in names.values() if (name or "").strip()}, key=len, reverse=True)
    for name in labeled:
        cleaned = cleaned.replace(f" ({name})", "")
    return cleaned


def _link_kit_codes(text: str, kits: list[str]) -> Markup:
    ordered = sorted({kit for kit in kits if kit}, key=len, reverse=True)
    if not text or not ordered:
        return Markup(escape(text or ""))
    pattern = re.compile("|".join(re.escape(kit) for kit in ordered))
    chunks: list[Markup] = []
    cursor = 0
    for found in pattern.finditer(text):
        chunks.append(escape(text[cursor:found.start()]))
        kit = found.group(0)
        href = escape(f"{_GEDMATCH_KIT}{quote(kit, safe='')}")
        chunks.append(Markup(f'<a href="{href}">{escape(kit)}</a>'))
        cursor = found.end()
    chunks.append(escape(text[cursor:]))
    return Markup("").join(chunks)


def _kinship_view(db: Session, source: str, match: str) -> tuple[dict, dict | None, str]:
    forecast, names = forecast_for_pair(db, SPACE_ID, _measures_for_pair(db, source, match), source, match)
    public = dict(forecast)
    public["summary"] = _drop_kit_names(forecast["summary"], names)
    kits = list(dict.fromkeys([*names, source, match]))
    saved = None
    saved_choice = ""
    row = _find_kinship(db, source, match)
    if row is not None:
        merged = apply_manual(public, row.relation, row.parent_kit, source, match, None)
        saved = {"sentence": _link_kit_codes(merged["saved_sentence"], kits)}
        saved_choice = merged["saved_choice"]
    public["summary"] = _link_kit_codes(public["summary"], kits)
    return public, saved, saved_choice


def _editor(user: User | None) -> bool:
    return user is not None and can_edit_kinship(user)


_NOT_COMPARED = "Гэтыя наборы не параўноўваліся, прагноз сваяцтва не будуецца."


def _empty_match(source: str, match: str) -> dict:
    return {
        "source_kit": source,
        "match_kit": match,
        "source_name": "",
        "name": "",
        "total_cm": None,
        "largest_cm": None,
        "generations": None,
        "overlap": None,
        "date_compared": "",
        "company": "",
    }


def _require_editor(user: User | None) -> None:
    if not _editor(user):
        raise HTTPException(status_code=403, detail="Недастаткова правоў.")


@router.get("/novogrudok/{source_kit}/{match_kit}")
def novogrudok_pair(
    request: Request,
    source_kit: str,
    match_kit: str,
    db: Session = Depends(get_db),
):
    source = _clean_kit(source_kit)
    other = _clean_kit(match_kit)
    if not source or not other or source == other:
        raise HTTPException(status_code=404, detail="Супадзенне не знойдзена.")
    match = cluster_match(db, SPACE_ID, source, other) or cluster_match(db, SPACE_ID, other, source)
    user, spaces = load_session(request, db)
    if match is None:
        return render(
            request,
            "novogrudok_pair.html",
            user=user,
            spaces=spaces,
            match=_empty_match(source, other),
            forecast={"summary": _NOT_COMPARED},
            saved=None,
            saved_choice="",
            kinship_options=[],
            kinship_editor=False,
            section="novogrudok",
        )
    forecast, saved, saved_choice = _kinship_view(db, match["source_kit"], match["match_kit"])
    return render(
        request,
        "novogrudok_pair.html",
        user=user,
        spaces=spaces,
        match=match,
        forecast=forecast,
        saved=saved,
        saved_choice=saved_choice,
        kinship_options=kinship_form_options(match["source_kit"], match["match_kit"]),
        kinship_editor=_editor(user),
        section="novogrudok",
    )


@router.post("/novogrudok/kinship")
def save_novogrudok_kinship(
    request: Request,
    source_kit: str = Form(""),
    match_kit: str = Form(""),
    relation: str = Form(""),
    db: Session = Depends(get_db),
):
    user, _spaces = load_session(request, db)
    _require_editor(user)
    source = _clean_kit(source_kit)
    match = _clean_kit(match_kit)
    back = _pair_url(source, match)
    if not source or not match or source == match or not _known_pair(db, source, match):
        return redirect(request, "/novogrudok", "Пазначце два розныя наборы з супадзенняў.", "error")
    stored_choice = store_kinship_choice(relation, source, match)
    if stored_choice is None:
        return redirect(request, back, "Невядомая сувязь.", "error")
    stored, parent_kit = stored_choice
    low, high = _pair_kits(source, match)
    row = _find_kinship(db, source, match)
    if row is None:
        row = GedMatchKinship(
            space_id=SPACE_ID,
            kit_low=low,
            kit_high=high,
            relation=stored,
            parent_kit=parent_kit,
            created_at=utcnow(),
        )
        db.add(row)
    else:
        row.relation = stored
        row.parent_kit = parent_kit
    db.commit()
    return redirect(request, back, "Сувязь захавана.")


@router.post("/novogrudok/kinship/delete")
def delete_novogrudok_kinship(
    request: Request,
    source_kit: str = Form(""),
    match_kit: str = Form(""),
    db: Session = Depends(get_db),
):
    user, _spaces = load_session(request, db)
    _require_editor(user)
    source = _clean_kit(source_kit)
    match = _clean_kit(match_kit)
    row = _find_kinship(db, source, match) if source and match else None
    if row is None:
        return redirect(request, _pair_url(source, match), "Такой сувязі няма.", "error")
    db.delete(row)
    db.commit()
    target = _pair_url(source, match)
    if cluster_match(db, SPACE_ID, source, match) is None:
        target = "/novogrudok"
    return redirect(request, target, "Сувязь выдалена.")
