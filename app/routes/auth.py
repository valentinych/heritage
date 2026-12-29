from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import (
    LoginGuard,
    hash_password,
    normalize_email,
    normalize_kit,
    password_error,
    unset_password_hash,
    validate_username,
    verify_login,
)
from app.deps import get_db, load_session
from app.models import User
from app.templating import redirect, render
from app.util import utcnow

_USERNAME_ERROR = "Імя можа змяшчаць літары, лічбы, кропку, _ і -. Даўжыня ад 2 да 64."
_DUPLICATE_USERNAME = "Такое імя ўжо занята."
_EMAIL_ERROR = "Пазначце пошту выгляду name@example.com."
_DUPLICATE_EMAIL = "Гэта пошта ўжо прывязана да іншага ўліковага запісу."
_RESET_MISMATCH = "Імя і пошта не супадаюць."
_KIT_ERROR = "Пазначце нумар KIT выгляду LK9797012."
_DUPLICATE_KIT = "Гэты нумар KIT ужо прывязаны да іншага ўліковага запісу."

router = APIRouter()


def _client_key(request: Request) -> str:
    if request.client is None:
        return "unknown"
    return request.client.host or "unknown"


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    user, _spaces = load_session(request, db)
    if user is not None:
        return redirect(request, "/")
    count = db.scalar(select(User.id).limit(1))
    return render(request, "login.html", user=None, setup_needed=count is None)


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    guard: LoginGuard = request.app.state.login_guard
    key = _client_key(request)
    if guard.too_many(key):
        return render(
            request,
            "login.html",
            status_code=429,
            user=None,
            setup_needed=False,
            error="Занадта шмат спроб. Пачакайце і паспрабуйце яшчэ раз.",
        )
    user = db.scalar(select(User).where(User.username == username.strip()))
    if user is not None and user.must_set_password:
        return render(
            request,
            "login.html",
            user=None,
            setup_needed=False,
            choose_password=True,
            username=user.username,
        )
    if not verify_login(user, password) or user is None:
        guard.record_failure(key)
        return render(
            request,
            "login.html",
            status_code=401,
            user=None,
            setup_needed=False,
            error="Няправільнае імя або пароль.",
        )
    guard.clear(key)
    request.session.clear()
    request.session["user_id"] = user.id
    return redirect(request, "/")


@router.post("/login/password")
def choose_password(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    password_repeat: str = Form(""),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.username == username.strip()))
    if user is None or not user.must_set_password:
        return redirect(request, "/login")
    error = password_error(password)
    if error is None and password != password_repeat:
        error = "Паролі не супадаюць."
    if error:
        return render(
            request,
            "login.html",
            status_code=400,
            user=None,
            setup_needed=False,
            choose_password=True,
            username=user.username,
            error=error,
        )
    user.password_hash = hash_password(password)
    user.must_set_password = False
    db.commit()
    request.session.clear()
    request.session["user_id"] = user.id
    return redirect(request, "/")


def _email_taken(db: Session, email: str, skip_user_id: int | None = None) -> bool:
    query = select(User.id).where(User.email == email)
    if skip_user_id is not None:
        query = query.where(User.id != skip_user_id)
    return db.scalar(query) is not None


def _register_page(
    request: Request,
    *,
    username: str = "",
    email: str = "",
    error: str | None = None,
    status_code: int = 200,
):
    return render(
        request,
        "register.html",
        status_code=status_code,
        user=None,
        section="register",
        username=username,
        email=email,
        error=error,
    )


@router.get("/register")
def register_form(request: Request, db: Session = Depends(get_db)):
    user, _spaces = load_session(request, db)
    if user is not None:
        return redirect(request, "/account")
    return _register_page(request)


@router.post("/register")
def register_submit(
    request: Request,
    username: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    clean = validate_username(username)
    clean_email = normalize_email(email)
    error = None if clean is None else password_error(password)
    if clean is None:
        error = _USERNAME_ERROR
    elif clean_email is None:
        error = _EMAIL_ERROR
    elif error is None and db.scalar(select(User.id).where(User.username == clean)):
        error = _DUPLICATE_USERNAME
    elif error is None and _email_taken(db, clean_email):
        error = _DUPLICATE_EMAIL
    if error:
        return _register_page(
            request,
            username=username.strip(),
            email=email.strip(),
            error=error,
            status_code=400,
        )
    account = User(
        username=clean,
        email=clean_email,
        password_hash=hash_password(password),
        must_set_password=False,
        is_admin=False,
        created_at=utcnow(),
    )
    db.add(account)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _register_page(
            request,
            username=clean or "",
            email=clean_email or "",
            error=_DUPLICATE_USERNAME,
            status_code=400,
        )
    request.session.clear()
    request.session["user_id"] = account.id
    return redirect(request, "/")


def _kit_taken(db: Session, kit: str, skip_user_id: int | None = None) -> bool:
    if not kit:
        return False
    query = select(User.id).where(User.kit == kit)
    if skip_user_id is not None:
        query = query.where(User.id != skip_user_id)
    return db.scalar(query) is not None


def _account_page(
    request: Request,
    user: User,
    *,
    username: str | None = None,
    email: str | None = None,
    kit: str | None = None,
    profile_error: str | None = None,
    password_error: str | None = None,
    status_code: int = 200,
):
    return render(
        request,
        "account.html",
        status_code=status_code,
        user=user,
        section="account",
        username=user.username if username is None else username,
        email=user.email if email is None else email,
        kit=user.kit if kit is None else kit,
        profile_error=profile_error,
        password_error=password_error,
    )


@router.get("/account")
def account_form(request: Request, db: Session = Depends(get_db)):
    user, _spaces = load_session(request, db)
    if user is None:
        return redirect(request, "/login")
    return _account_page(request, user)


@router.post("/account")
def account_save(
    request: Request,
    username: str = Form(""),
    email: str = Form(""),
    kit: str = Form(""),
    db: Session = Depends(get_db),
):
    user, _spaces = load_session(request, db)
    if user is None:
        return redirect(request, "/login")
    clean = validate_username(username)
    clean_email = normalize_email(email)
    clean_kit = normalize_kit(kit)
    error = None
    if clean is None:
        error = _USERNAME_ERROR
    elif clean_email is None:
        error = _EMAIL_ERROR
    elif clean_kit is None:
        error = _KIT_ERROR
    elif db.scalar(select(User.id).where(User.username == clean, User.id != user.id)):
        error = _DUPLICATE_USERNAME
    elif _email_taken(db, clean_email, user.id):
        error = _DUPLICATE_EMAIL
    elif _kit_taken(db, clean_kit, user.id):
        error = _DUPLICATE_KIT
    if error:
        return _account_page(
            request,
            user,
            username=username.strip(),
            email=email.strip(),
            kit=kit.strip(),
            profile_error=error,
            status_code=400,
        )
    user.username = clean
    user.email = clean_email
    user.kit = clean_kit
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _account_page(
            request,
            user,
            username=clean,
            email=clean_email,
            kit=clean_kit,
            profile_error=_DUPLICATE_USERNAME,
            status_code=400,
        )
    return redirect(request, "/account", "Звесткі захаваны.")


@router.post("/account/password")
def account_password(
    request: Request,
    current_password: str = Form(""),
    password: str = Form(""),
    password_repeat: str = Form(""),
    db: Session = Depends(get_db),
):
    user, _spaces = load_session(request, db)
    if user is None:
        return redirect(request, "/login")
    if not verify_login(user, current_password):
        return _account_page(
            request,
            user,
            password_error="Няправільны бягучы пароль.",
            status_code=400,
        )
    error = password_error(password)
    if error is None and password != password_repeat:
        error = "Паролі не супадаюць."
    if error:
        return _account_page(request, user, password_error=error, status_code=400)
    user.password_hash = hash_password(password)
    user.must_set_password = False
    db.commit()
    return redirect(request, "/account", "Пароль абноўлены.")


@router.post("/account/email")
def bind_email(
    request: Request,
    email: str = Form(""),
    db: Session = Depends(get_db),
):
    user, _spaces = load_session(request, db)
    if user is None:
        return redirect(request, "/login")
    if (user.email or "").strip():
        return redirect(request, "/")
    clean_email = normalize_email(email)
    if clean_email is None:
        return redirect(request, "/", "Пазначце пошту выгляду name@example.com.", "error")
    if _email_taken(db, clean_email, user.id):
        return redirect(request, "/", "Гэта пошта ўжо прывязана да іншага ўліковага запісу.", "error")
    user.email = clean_email
    db.commit()
    return redirect(request, "/", "Пошта захавана.")


def _reset_page(
    request: Request,
    *,
    username: str = "",
    email: str = "",
    error: str | None = None,
    status_code: int = 200,
):
    return render(
        request,
        "reset.html",
        status_code=status_code,
        user=None,
        username=username,
        email=email,
        error=error,
    )


@router.get("/reset")
def reset_form(request: Request, db: Session = Depends(get_db)):
    user, _spaces = load_session(request, db)
    if user is not None:
        return redirect(request, "/")
    return _reset_page(request)


@router.post("/reset")
def reset_submit(
    request: Request,
    username: str = Form(""),
    email: str = Form(""),
    password: str = Form(""),
    password_repeat: str = Form(""),
    db: Session = Depends(get_db),
):
    guard: LoginGuard = request.app.state.login_guard
    key = "reset:" + _client_key(request)
    if guard.too_many(key):
        return _reset_page(
            request,
            username=username.strip(),
            email=email.strip(),
            error="Занадта шмат спроб. Пачакайце і паспрабуйце яшчэ раз.",
            status_code=429,
        )
    clean_email = normalize_email(email)
    user = db.scalar(select(User).where(User.username == username.strip()))
    stored = (user.email or "").strip().lower() if user is not None else ""
    if user is None or not stored or clean_email is None or stored != clean_email:
        guard.record_failure(key)
        return _reset_page(
            request,
            username=username.strip(),
            email=email.strip(),
            error=_RESET_MISMATCH,
            status_code=400,
        )
    error = password_error(password)
    if error is None and password != password_repeat:
        error = "Паролі не супадаюць."
    if error:
        return _reset_page(
            request,
            username=user.username,
            email=clean_email,
            error=error,
            status_code=400,
        )
    user.password_hash = hash_password(password)
    user.must_set_password = False
    db.commit()
    guard.clear(key)
    return redirect(request, "/login", "Пароль абноўлены. Увайдзіце з новым паролем.")


@router.post("/logout")
def logout(request: Request):
    request.session.clear()
    return redirect(request, "/login")
