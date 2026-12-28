from __future__ import annotations

import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import LoginGuard
from app.deps import get_db, load_session
from app.models import UserCemetery
from app.services.mogilki import (
    PAGE_SIZE,
    listed_people,
    load_bundle,
    load_map,
    parse_year,
    search_burials,
)
from app.templating import redirect, render
from app.util import paginate, pager

router = APIRouter()


def _client_key(request: Request) -> str:
    host = "unknown" if request.client is None else (request.client.host or "unknown")
    return "mogilki:" + host


def _same_secret(got: str, expected: str) -> bool:
    got_b = got.encode()
    expected_b = expected.encode()
    if len(got_b) != len(expected_b):
        secrets.compare_digest(expected_b, expected_b)
        return False
    return secrets.compare_digest(got_b, expected_b)


def _unlocked(request: Request) -> bool:
    return request.session.get("mogilki") is True


def _catalog() -> list[dict]:
    rows = load_bundle().get("cemeteries") or []
    return [row for row in rows if (row.get("id") or "").strip() and (row.get("name") or "").strip()]


def _mine_cemeteries(db: Session, user_id: int) -> list[dict]:
    saved = set(
        db.scalars(select(UserCemetery.cemetery_id).where(UserCemetery.user_id == user_id))
    )
    return [{"id": row["id"], "name": row["name"]} for row in _catalog() if row["id"] in saved]


def _map_for_request(request: Request, db: Session) -> dict:
    """Cemetery map. A signed-in user also gets the cemeteries they added for themselves."""
    payload = load_map()
    user, _spaces = load_session(request, db)
    if user is None:
        return payload
    layers = list(payload.get("layers") or [])
    layers.append(
        {
            "id": "mine",
            "name": "Мои объекты",
            "color": "#7C3AED",
            "on": True,
            "names": [item["name"] for item in _mine_cemeteries(db, user.id)],
        }
    )
    return {**payload, "layers": layers}


def _query(request: Request, name: str) -> str:
    return (request.query_params.get(name) or "").strip()


def _page_number(request: Request) -> int:
    raw = _query(request, "page") or "1"
    try:
        return int(raw)
    except ValueError:
        return 1


def _search_params(request: Request) -> dict[str, str]:
    params = {}
    for name in ("cemetery", "surname", "year"):
        value = _query(request, name)
        if value:
            params[name] = value
    page = _query(request, "page")
    if page:
        params["page"] = page
    return params


def _return_path(request: Request) -> str:
    """Keep the search filters across the password POST."""
    params = _search_params(request)
    if not params:
        return "/mogilki"
    return "/mogilki?" + urlencode(params)


def _list_context(request: Request) -> dict:
    cemetery = _query(request, "cemetery")
    surname = _query(request, "surname")
    year_text = _query(request, "year")
    year, year_ok = parse_year(year_text)
    searching = bool(cemetery or surname or year_text)
    context = {
        "cemetery_query": cemetery,
        "surname_query": surname,
        "year_query": year_text,
        "searching": searching,
        "results": [],
        "total": 0,
        "pager": None,
        "status": "Загрузка спісаў.",
    }
    if not searching:
        return context
    if not year_ok:
        context["status"] = "Год патрэбны чатырма лічбамі."
        return context
    rows = search_burials(cemetery, surname, year)
    current, pages, offset = paginate(_page_number(request), PAGE_SIZE, len(rows))
    page_rows = rows[offset : offset + PAGE_SIZE]
    context["results"] = listed_people(page_rows)
    context["total"] = len(rows)
    context["pager"] = pager("/mogilki", current, pages, cemetery=cemetery, surname=surname, year=year_text)
    if not rows:
        context["status"] = "Нічога не знойдзена."
    else:
        context["status"] = "Знойдзена: " + str(len(rows)) + "."
    return context


@router.get("/mogilki")
def mogilki_page(request: Request, db: Session = Depends(get_db)):
    if not _unlocked(request):
        return render(request, "mogilki.html", unlocked=False, gate_action=_return_path(request))
    user, _spaces = load_session(request, db)
    mine = _mine_cemeteries(db, user.id) if user is not None else []
    saved = {item["id"] for item in mine}
    addable = [{"id": row["id"], "name": row["name"]} for row in _catalog() if row["id"] not in saved]
    return render(
        request,
        "mogilki.html",
        unlocked=True,
        user=user,
        my_cemeteries=mine,
        addable=addable,
        **_list_context(request),
    )


@router.post("/mogilki/mine")
def mogilki_add_mine(
    request: Request,
    cemetery: str = Form(""),
    db: Session = Depends(get_db),
):
    """Pin an existing cemetery to the signed-in user. No other account can be chosen."""
    if not _unlocked(request):
        return redirect(request, "/mogilki")
    user, _spaces = load_session(request, db)
    if user is None:
        return redirect(request, "/mogilki")
    cemetery_id = cemetery.strip()
    known = next((row for row in _catalog() if row["id"] == cemetery_id), None)
    if known is not None:
        already = db.scalar(
            select(UserCemetery.id).where(
                UserCemetery.user_id == user.id,
                UserCemetery.cemetery_id == cemetery_id,
            )
        )
        if already is None:
            db.add(UserCemetery(user_id=user.id, cemetery_id=cemetery_id))
            db.commit()
    return redirect(request, "/mogilki")


@router.post("/mogilki")
def mogilki_login(request: Request, password: str = Form("")):
    guard: LoginGuard = request.app.state.login_guard
    key = _client_key(request)
    gate_action = _return_path(request)
    if guard.too_many(key):
        return render(
            request,
            "mogilki.html",
            status_code=429,
            unlocked=False,
            gate_action=gate_action,
            error="Занадта шмат спроб. Пачакайце і паспрабуйце яшчэ раз.",
        )
    expected = request.app.state.settings.mogilki_password
    if not expected or not _same_secret(password, expected):
        guard.record_failure(key)
        return render(
            request,
            "mogilki.html",
            status_code=401,
            unlocked=False,
            gate_action=gate_action,
            error="Няправільны пароль.",
        )
    guard.clear(key)
    request.session["mogilki"] = True
    return redirect(request, gate_action)


@router.post("/mogilki/logout")
def mogilki_logout(request: Request):
    request.session.pop("mogilki", None)
    return redirect(request, "/mogilki")


@router.get("/mogilki/data")
def mogilki_data(request: Request):
    if not _unlocked(request):
        return JSONResponse({"detail": "Патрэбны пароль."}, status_code=401)
    return load_bundle()


@router.get("/mogilki/map")
def mogilki_map(request: Request, db: Session = Depends(get_db)):
    if not _unlocked(request):
        return JSONResponse({"detail": "Патрэбны пароль."}, status_code=401)
    return _map_for_request(request, db)
