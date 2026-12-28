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


def test_parents_and_children_are_shown_as_one_ladder(tmp_path):
    kin = json.loads((DATA_DIR / "kins" / "NM0937.json").read_text(encoding="utf-8"))
    assert {"NM0937", "NM0938", "NM0970"} <= set(kin["families"])
    ladder = [(line["level"], line["role"], line["names"][0][0]) for line in kin["lines"] if line["t"] == "p"]
    assert ladder[:4] == [(0, "муж", "Jakub"), (0, "жонка", "Antonina"),
                          (1, "сын", "Wincenty"), (1, "жонка сына", "Małgorzata")]
    with _client(tmp_path) as client:
        page = client.get("/mk/podstarzynie").text
        for number in kin["families"]:
            assert page.count(f'id="{number}"') == 1, number


def test_every_family_stays_reachable_and_every_link_finds_it(tmp_path):
    with _client(tmp_path) as client:
        shown, linked = {}, []
        for path in sorted((DATA_DIR / "places").glob("*.json")):
            page = client.get(f"/mk/{path.stem}").text
            anchors = re.findall(r'id="((?:NM|DU|DK|KR|ST|P)\d{3,4})"', page)
            assert len(anchors) == len(set(anchors)), path.stem
            shown[path.stem] = set(anchors)
            for slug, number in re.findall(r'href="(?:/mk/([a-z0-9-]+))?#((?:NM|DU|DK|KR|ST|P)\d{3,4})"', page):
                linked.append((slug or path.stem, number, path.stem))
        broken = [link for link in linked if link[1] not in shown[link[0]]]
        assert not broken, broken[:5]
        families = json.loads((DATA_DIR / "index.json").read_text(encoding="utf-8"))["families"]
        assert len(set().union(*shown.values())) == families


def test_two_tabs_and_a_surname_shows_kins_families_and_godparents(tmp_path):
    units = json.loads((DATA_DIR / "surname_units.json").read_text(encoding="utf-8"))
    butrym = units["butrym"]["units"]
    assert any(unit["kin"] and unit["id"] == "NM0937" for unit in butrym)
    assert any(not unit["member"] for unit in butrym)
    with _client(tmp_path) as client:
        for path, current in (("/mk", "Паводле населеных пунктаў"), ("/mk/prozvishchy", "Паводле прозвішчаў")):
            page = client.get(path).text
            assert f'aria-current="page">{current}</a>' in page
        assert 'href="/mk/prozvishchy/butrym"' in page
        page = client.get("/mk/prozvishchy/butrym").text
        assert 'id="NM0938"' in page and 'mk-hit"' in page
        assert "хросны або сведка" in page
        assert client.get("/mk/prozvishchy/no-such-name").status_code == 404


def test_every_surname_points_at_something_that_exists(tmp_path):
    listing = json.loads((DATA_DIR / "surnames.json").read_text(encoding="utf-8"))
    units = json.loads((DATA_DIR / "surname_units.json").read_text(encoding="utf-8"))
    assert [item["slug"] for item in listing] == sorted(units)
    largest = sorted(listing, key=lambda item: -item["count"])[:3]
    with _client(tmp_path) as client:
        for item in largest + listing[::40]:
            page = client.get(f"/mk/prozvishchy/{item['slug']}")
            assert page.status_code == 200, item["slug"]
            assert page.text.count('class="mk-family mk-unit') == item["count"], item["slug"]
            assert not re.search(r"(docs|drive)\.google", page.text), item["slug"]
            assert not re.search("[ИиЩщЪъ]", page.text.split('class="mk"', 1)[1]), item["slug"]

