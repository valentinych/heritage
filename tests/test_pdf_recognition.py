import io
from urllib.parse import urlparse

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def client(tmp_path):
    settings = Settings(
        secret="test-secret-value",
        data_dir=tmp_path,
        admin_user="admin",
        admin_password="password123",
        cookie_secure=False,
        production=False,
    )
    application = create_app(settings)
    with TestClient(application) as test_client:
        yield test_client


def _login(client: TestClient) -> None:
    response = client.post(
        "/login",
        data={"username": "admin", "password": "password123"},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text


def _pdf_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (160, 200), "white").save(buffer, "PDF", resolution=72)
    return buffer.getvalue()


def test_anonymous_cannot_upload_and_saved_table_outlives_the_pdf(client, tmp_path):
    anonymous = client.post(
        "/pdf",
        files={"pdf": ("opis.pdf", _pdf_bytes(), "application/pdf")},
        follow_redirects=False,
    )
    assert anonymous.status_code == 303
    assert urlparse(anonymous.headers["location"]).path == "/login"
    assert not (tmp_path / "pdf-recognition").exists()

    _login(client)
    rejected = client.post(
        "/pdf",
        files={"pdf": ("notes.txt", b"this is not a pdf", "text/plain")},
        follow_redirects=False,
    )
    assert rejected.status_code == 400
    assert "Гэта не PDF" in rejected.text
    assert not (tmp_path / "pdf-recognition").exists()

    uploaded = client.post(
        "/pdf",
        files={"pdf": ("opis.pdf", _pdf_bytes(), "application/pdf")},
        follow_redirects=False,
    )
    assert uploaded.status_code == 303, uploaded.text
    job_path = urlparse(uploaded.headers["location"]).path
    preview = client.get(job_path)
    assert preview.status_code == 200
    assert "script-src 'none'" in preview.headers["content-security-policy"]
    assert 'class="pdf-pair"' in preview.text
    assert "<img " in preview.text

    saved = client.post(
        f"{job_path}/save",
        data={
            "page": ["1"],
            "case": ["12"],
            "title": ["Дело о земле"],
            "start": ["1903"],
            "end": ["1904"],
            "quantity": ["4"],
            "note": ["сверено"],
        },
        follow_redirects=False,
    )
    assert saved.status_code == 303

    stored = client.get(job_path)
    assert "Дело о земле" in stored.text
    assert "Выдаліць PDF з сервера" in stored.text
    removed = client.post(f"{job_path}/delete-pdf", follow_redirects=False)
    assert removed.status_code == 303

    opened = client.get(job_path)
    assert opened.status_code == 200
    assert "Дело о земле" in opened.text
    assert "PDF выдалены з сервера" in opened.text
    assert "<img " not in opened.text
    missing = client.get(f"{job_path}/pages/1")
    assert missing.status_code == 404

    job_dir = next((tmp_path / "pdf-recognition").glob("*/*"))
    assert (job_dir / "table.json").is_file()
    assert not (job_dir / "source.pdf").exists()
    assert "Дело о земле" in (job_dir / "table.json").read_text(encoding="utf-8")

    history = client.get("/pdf")
    assert history.status_code == 200
    assert "opis.pdf" in history.text
    assert "Распазнаць PDF" in history.text

    workbook = client.get(f"{job_path}/xlsx")
    assert workbook.status_code == 200
    assert workbook.content[:2] == b"PK"
    book = load_workbook(io.BytesIO(workbook.content))
    sheet = book.active
    assert sheet["A1"].value == "Номер дела"
    assert sheet["B2"].value == "Дело о земле"
    assert sheet["E2"].value == 4
