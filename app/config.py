from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Settings:
    secret: str
    data_dir: Path
    admin_user: str
    admin_password: str
    cookie_secure: bool
    production: bool
    mogilki_password: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        load_dotenv(Path(".env"))
        data_dir = Path(os.environ.get("HERITAGE_DATA_DIR", "data")).resolve()
        return cls(
            secret=os.environ.get("HERITAGE_SECRET", ""),
            data_dir=data_dir,
            admin_user=os.environ.get("HERITAGE_ADMIN_USER", ""),
            admin_password=os.environ.get("HERITAGE_ADMIN_PASSWORD", ""),
            cookie_secure=os.environ.get("HERITAGE_COOKIE_SECURE", "0") == "1",
            production=os.environ.get("HERITAGE_ENV", "") == "production",
            mogilki_password=os.environ.get("MOGILKI_PASSWORD") or "",
        )


def normalize_settings(settings: Settings) -> Settings:
    secret = settings.secret
    if not secret:
        if settings.production:
            raise RuntimeError("Задайте HERITAGE_SECRET не короче 16 символов.")
        secret = "dev-only-secret"
    if settings.production and len(secret) < 16:
        raise RuntimeError("Задайте HERITAGE_SECRET не короче 16 символов.")
    if secret != settings.secret:
        return replace(settings, secret=secret)
    return settings
