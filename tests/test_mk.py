import json
import re

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.routes.mk import DATA_DIR


def _client(tmp_path):
    settings = Settings(
        secret="test-secret-value",
        data_dir=tmp_path,
        admin_user="admin",
        admin_password="password123",
        cookie_secure=False,
        production=False,
    )
    return TestClient(create_app(settings))


def test_mk_pages_are_public_and_belarusian(tmp_path):
    index = json.loads((DATA_DIR / "index.json").read_text(encoding="utf-8"))
    with _client(tmp_path) as client:
        home = client.get("/")
        assert 'href="/mk"' in home.text and "Сем’і паводле запісаў МК" in home.text
        listing = client.get("/mk")
        assert listing.status_code == 200
        assert "script-src 'none'" in listing.headers["content-security-policy"]
        for place in index["places"]:
            assert f'href="/mk/{place["slug"]}"' in listing.text
        page = client.get("/mk/nowa-mysz")
        assert page.status_code == 200
        assert "Нараджэнне / хрышчэнне" in page.text
        assert "familysearch.org" in page.text
        assert client.get("/mk/bez-vioski").status_code == 200


def test_mk_unknown_place(tmp_path):
    with _client(tmp_path) as client:
        for path in ("/mk/no-such-place", "/mk/..%2Findex", "/mk/index.json"):
            assert client.get(path).status_code == 404


def test_every_mk_page_renders_without_google_links(tmp_path):
    with _client(tmp_path) as client:
        for path in sorted((DATA_DIR / "places").glob("*.json")):
            page = client.get(f"/mk/{path.stem}")
            assert page.status_code == 200, path.stem
            assert not re.search(r"(docs|drive)\.google", page.text), path.stem
            assert "★" not in page.text, path.stem
            assert not re.search("[ИиЩщЪъ]", page.text.split('class="mk"', 1)[1]), path.stem


def test_village_is_found_by_its_names_and_holds_families_from_elsewhere(tmp_path):
    with _client(tmp_path) as client:
        listing = client.get("/mk").text
        for name in ("Podstarzynie", "Podstarzyny", "Падстарынне", "Пастарынне"):
            assert name in listing
        village = client.get("/mk/podstarzynie").text
        # Born there, but listed under another village; and the same couple without a village.
        assert 'id="NM0932"' in village and 'id="NM0870"' in village
        assert 'id="NM0870"' not in client.get("/mk/bez-vioski").text
