import re
from dataclasses import replace
from urllib.parse import urlencode

from sqlalchemy import select

from app.models import User
from tests.test_heritage import client, login


def _object_names(html: str) -> list[str]:
    match = re.search(r'id="my-object-names"(.*?)</ul>', html, re.S)
    assert match is not None, html
    return re.findall(r"<li>([^<]*)</li>", match.group(1))


def test_mogilki_password_gate(client):
    page = client.get("/mogilki")
    assert page.status_code == 200
    assert "Пароль" in page.text
    assert "Абдулаев" not in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert "tile.openstreetmap.org" in page.headers["content-security-policy"]
    assert page.headers["referrer-policy"] == "strict-origin-when-cross-origin"

    login_page = client.get("/login")
    assert login_page.headers["referrer-policy"] == "same-origin"
    assert "script-src 'none'" in login_page.headers["content-security-policy"]
    assert "tile.openstreetmap.org" not in login_page.headers["content-security-policy"]

    missing = client.post("/mogilki", data={})
    assert missing.status_code == 401
    assert "Пароль" in missing.text
    assert 'id="map"' not in missing.text

    wrong = client.post("/mogilki", data={"password": "nope"})
    assert wrong.status_code == 401
    assert "Няправільны пароль." in wrong.text
    assert client.get("/mogilki/data").status_code == 401
    assert client.get("/mogilki/map").status_code == 401

    opened = client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    assert opened.status_code == 303
    payload = client.get("/mogilki/data")
    assert payload.status_code == 200
    body = payload.json()
    assert len(body["cemeteries"]) == 43
    assert {item["name"] for item in body["cemeteries"]} >= {
        "Щорсы",
        "Авдеевичи",
        "Вселюб Католическое",
        "Любча Ленина",
        "Малаховцы",
        "Гордейчики",
        "Тиунцы",
    }
    assert all(item["name"] != "Кладбище" for item in body["cemeteries"])
    assert all(item["lat"] is not None for item in body["cemeteries"])
    assert any(row.get("s") == "Абдулаев" and row.get("by") == 1961 and row.get("dy") == 1989 for row in body["burials"])
    places = client.get("/mogilki/map").json()
    layer_ids = {item["id"] for item in places["layers"]}
    assert "navahrudak" in layer_ids
    assert "indexed" in layer_ids
    assert len(places["layers"]) > 3
    assert len(places["points"]) > 1000
    assert any(row.get("s") == "Адаскевич" and row.get("sec") == "2" and row.get("rw") == "1" for row in body["burials"])
    assert any("Дуткин" in row.get("note", "") for row in body["burials"])
    assert " Щ" not in "".join(item["name"] for item in body["cemeteries"])

    ready = client.get("/mogilki")
    assert 'id="map"' in ready.text
    assert "Абдулаев" not in ready.text
    assert client.get("/mogilki/vendor/leaflet.js").status_code == 200


def test_mogilki_cemetery_query_survives_the_gate(client):
    action = "/mogilki?" + urlencode({"cemetery": "Новосады"})
    locked = client.get("/mogilki", params={"cemetery": "Новосады"})
    assert locked.status_code == 200
    assert "Пароль" in locked.text
    assert f'action="{action}"' in locked.text
    assert "Абдулаев" not in locked.text

    wrong = client.post("/mogilki", params={"cemetery": "Новосады"}, data={"password": "nope"})
    assert wrong.status_code == 401
    assert f'action="{action}"' in wrong.text

    opened = client.post(
        "/mogilki",
        params={"cemetery": "Новосады"},
        data={"password": "test-graves-password"},
        follow_redirects=False,
    )
    assert opened.status_code == 303
    assert opened.headers["location"].endswith(action)
    ready = client.get(opened.headers["location"])
    assert 'id="map"' in ready.text
    assert 'name="cemetery"' in ready.text
    script = client.get("/static/mogilki.js")
    assert script.status_code == 200
    assert 'queryValue("cemetery")' in script.text

    plain = client.get("/mogilki")
    assert 'id="search"' in plain.text
    assert 'value="Новосады"' not in plain.text


def test_mogilki_logout_keeps_heritage_session(client):
    login(client)
    client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    client.post("/mogilki/logout", follow_redirects=False)
    home = client.get("/", follow_redirects=False)
    assert home.status_code != 303 or home.headers.get("location") != "/login"
    assert client.get("/mogilki/data").status_code == 401
    assert client.get("/mogilki/map").status_code == 401


def test_my_objects_layer_is_private_cemeteries(client):
    anonymous = client.get("/mogilki")
    assert anonymous.status_code == 200
    assert "Мои объекты" not in anonymous.text
    assert 'action="/mogilki/mine"' not in anonymous.text

    client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    opened = client.get("/mogilki")
    assert opened.status_code == 200
    assert "Мои объекты" not in opened.text
    assert 'action="/mogilki/mine"' not in opened.text
    anon_map = client.get("/mogilki/map")
    assert anon_map.status_code == 200
    assert "Мои объекты" not in anon_map.text
    assert all(item.get("id") != "mine" for item in anon_map.json()["layers"])
    ignored = client.post("/mogilki/mine", data={"cemetery": "валевка"}, follow_redirects=False)
    assert ignored.status_code == 303

    created = client.post(
        "/register",
        data={"username": "reader", "email": "reader@example.com", "password": "reader-pass"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    db = client.app.state.session_factory()
    try:
        account = db.scalar(select(User).where(User.username == "reader"))
        account.email = "hidden@example.com"
        db.commit()
    finally:
        db.close()

    locked = client.get("/mogilki")
    assert "Мои объекты" not in locked.text
    assert "hidden@example.com" not in locked.text
    denied = client.get("/mogilki/map")
    assert denied.status_code == 401
    assert "Мои объекты" not in denied.text
    blocked = client.post("/mogilki/mine", data={"cemetery": "валевка"}, follow_redirects=False)
    assert blocked.status_code == 303

    client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    empty = client.get("/mogilki")
    assert "Мои объекты" in empty.text
    assert _object_names(empty.text) == []
    assert 'action="/mogilki/mine"' in empty.text
    assert ">Добавить</button>" in empty.text
    assert '<option value="валевка">Валевка</option>' in empty.text
    assert "hidden@example.com" not in empty.text
    assert "script-src 'self'" in empty.headers["content-security-policy"]
    assert "unsafe-inline" not in empty.headers["content-security-policy"]

    added = client.post("/mogilki/mine", data={"cemetery": "валевка"}, follow_redirects=True)
    assert added.status_code == 200
    assert _object_names(added.text) == ["Валевка"]
    assert '<option value="валевка">Валевка</option>' not in added.text
    again = client.post("/mogilki/mine", data={"cemetery": "валевка"}, follow_redirects=True)
    assert _object_names(again.text) == ["Валевка"]
    unknown = client.post("/mogilki/mine", data={"cemetery": "нет-такого"}, follow_redirects=True)
    assert _object_names(unknown.text) == ["Валевка"]

    payload = client.get("/mogilki/map")
    assert payload.status_code == 200
    mine = next(item for item in payload.json()["layers"] if item["name"] == "Мои объекты")
    assert mine["id"] == "mine"
    assert mine["names"] == ["Валевка"]
    assert "email" not in mine
    assert "hidden@example.com" not in payload.text
    assert all("@" not in name for name in mine["names"])
    for name in ("hvojka", "ruslan", "ruslan88", "Екатерина", "admin", "reader"):
        assert name not in mine["names"]
        assert name not in _object_names(added.text)
    assert "hidden@example.com" not in added.text
    assert "layer.names" in client.get("/static/mogilki.js").text

    client.post("/logout", follow_redirects=False)
    second = client.post(
        "/register",
        data={"username": "second", "email": "second@example.com", "password": "second-pass"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    other = client.get("/mogilki")
    assert "Мои объекты" in other.text
    assert _object_names(other.text) == []
    assert '<option value="валевка">Валевка</option>' in other.text
    other_map = client.get("/mogilki/map")
    other_mine = next(item for item in other_map.json()["layers"] if item["id"] == "mine")
    assert other_mine["names"] == []
    assert "hidden@example.com" not in other.text
    assert "hidden@example.com" not in other_map.text

    theirs = client.post("/mogilki/mine", data={"cemetery": "авдеевичи"}, follow_redirects=True)
    assert _object_names(theirs.text) == ["Авдеевичи"]
    assert "Валевка" not in _object_names(theirs.text)

    client.post("/logout", follow_redirects=False)
    login(client, "reader", "reader-pass")
    client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    back = client.get("/mogilki")
    assert _object_names(back.text) == ["Валевка"]
    assert "Авдеевичи" not in _object_names(back.text)
    back_map = client.get("/mogilki/map")
    back_mine = next(item for item in back_map.json()["layers"] if item["id"] == "mine")
    assert back_mine["names"] == ["Валевка"]
    assert "hidden@example.com" not in back.text


def test_mogilki_rate_limit(client):
    for _ in range(8):
        assert client.post("/mogilki", data={"password": "nope"}).status_code == 401
    blocked = client.post("/mogilki", data={"password": "test-graves-password"})
    assert blocked.status_code == 429
    assert "Занадта шмат спроб" in blocked.text


def _unlock_mogilki(client):
    opened = client.post("/mogilki", data={"password": "test-graves-password"}, follow_redirects=False)
    assert opened.status_code == 303


def _result_items(html: str) -> list[str]:
    match = re.search(r'id="results"[^>]*>(.*?)</ul>', html, re.S)
    assert match is not None, html
    return re.findall(r"<li>(.*?)</li>", match.group(1), re.S)


def _pager(html: str) -> str:
    match = re.search(r'<nav id="pager"[^>]*>.*?</nav>', html, re.S)
    assert match is not None, html
    return match.group(0)


def test_mogilki_page_size_is_twenty(client):
    _unlock_mogilki(client)
    page = client.get("/mogilki", params={"cemetery": "Гордейчики"})
    assert page.status_code == 200
    items = _result_items(page.text)
    assert len(items) == 20
    assert "Захарчик Елена Александровна" in items[0]
    assert "Циунчик Виктор Антонович" in items[-1]
    assert "Циунчик Анна Игнатьевна" not in page.text
    assert "Знойдзена: 24." in page.text
    pager = _pager(page.text)
    assert "hidden" not in pager
    assert "Старонка 1 з 2" in pager
    assert "Наступная старонка" in pager
    assert "Папярэдняя старонка" not in pager
    script = client.get("/static/mogilki.js")
    assert "PAGE_SIZE = 20" in script.text
    assert "LIMIT = 100" not in script.text


def test_mogilki_second_page_shows_next_records(client):
    _unlock_mogilki(client)
    page = client.get("/mogilki", params={"cemetery": "Гордейчики", "page": "2"})
    assert page.status_code == 200
    items = _result_items(page.text)
    assert len(items) == 4
    assert "Циунчик Анна Игнатьевна" in items[0]
    assert "Захарчик Якуб" in items[-1]
    assert "Захарчик Елена Александровна" not in "".join(items)
    pager = _pager(page.text)
    assert "Старонка 2 з 2" in pager
    assert "Папярэдняя старонка" in pager
    assert "Наступная старонка" not in pager
    assert "cemetery=" in pager


def test_mogilki_pagination_hidden_when_twenty_or_fewer(client):
    _unlock_mogilki(client)
    page = client.get("/mogilki", params={"cemetery": "Делятичи"})
    assert page.status_code == 200
    items = _result_items(page.text)
    assert len(items) == 9
    pager = _pager(page.text)
    assert "hidden" in pager
    assert "Наступная старонка" not in pager
    assert "Старонка" not in pager


def test_mogilki_out_of_range_page_is_clamped(client):
    _unlock_mogilki(client)
    high = client.get("/mogilki", params={"cemetery": "Гордейчики", "page": "99"})
    assert high.status_code == 200
    items = _result_items(high.text)
    assert len(items) == 4
    assert "Циунчик Анна Игнатьевна" in items[0]
    assert "Старонка 2 з 2" in high.text

    bad = client.get("/mogilki", params={"cemetery": "Гордейчики", "page": "nope"})
    assert bad.status_code == 200
    assert len(_result_items(bad.text)) == 20
    assert "Старонка 1 з 2" in bad.text

    zero = client.get("/mogilki", params={"cemetery": "Гордейчики", "page": "0"})
    assert zero.status_code == 200
    assert len(_result_items(zero.text)) == 20


def test_mogilki_filters_survive_paging(client):
    _unlock_mogilki(client)
    first = client.get("/mogilki", params={"surname": "Монич"})
    assert first.status_code == 200
    assert 'value="Монич"' in first.text
    first_items = _result_items(first.text)
    assert len(first_items) == 20
    pager = _pager(first.text)
    assert "surname=" in pager
    assert "page=2" in pager

    second = client.get("/mogilki", params={"surname": "Монич", "page": "2"})
    assert second.status_code == 200
    assert 'value="Монич"' in second.text
    second_items = _result_items(second.text)
    assert second_items
    assert first_items != second_items
    second_pager = _pager(second.text)
    assert "surname=" in second_pager
    assert "Старонка 2 з" in second_pager

    combined = client.get(
        "/mogilki",
        params={"cemetery": "Гордейчики", "surname": "Захарчик", "year": "1934"},
    )
    assert combined.status_code == 200
    assert 'value="Гордейчики"' in combined.text
    assert 'value="Захарчик"' in combined.text
    assert 'value="1934"' in combined.text
    combined_items = _result_items(combined.text)
    assert combined_items
    assert all("Захарчик" in item for item in combined_items)

    client.post("/mogilki/logout", follow_redirects=False)
    locked = client.get(
        "/mogilki",
        params={"cemetery": "Гордейчики", "surname": "Захарчик", "page": "2"},
    )
    assert locked.status_code == 200
    assert "Пароль" in locked.text
    assert "cemetery=" in locked.text
    assert "surname=" in locked.text
    assert "page=2" in locked.text
    assert "Захарчик" not in locked.text


def test_mogilki_stays_closed_without_a_password(client):
    client.app.state.settings = replace(client.app.state.settings, mogilki_password="")
    assert client.post("/mogilki", data={"password": ""}).status_code == 401
    assert client.get("/mogilki/data").status_code == 401
