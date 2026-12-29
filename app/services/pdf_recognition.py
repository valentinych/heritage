"""Store a user's PDF and turn it into an editable table with pdfkit.

Conversion is ``converter.scan`` from the pdfkit project: Poppler renders each
page, Tesseract drafts the cells, and this module keeps the saved table after
the PDF file is removed.
"""

from __future__ import annotations

import io
import json
import logging
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

MAX_PDF_BYTES = 50 * 1024 * 1024
_JOB_ID = re.compile(r"^[a-f0-9]{32}$")
_HEADERS = [
    "Номер дела",
    "Наименование",
    "Дата с",
    "Дата по",
    "Количество",
    "Язык",
    "Описание",
    "Ц",
    "Статус",
    "defekt",
    "Примечание",
]


class RecognitionError(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


def pdfkit_root() -> Path:
    import os

    override = os.environ.get("PDFKIT_ROOT", "").strip()
    if override:
        return Path(override)
    heritage_root = Path(__file__).resolve().parents[2]
    bundled = heritage_root / "pdfkit"
    if (bundled / "converter.py").is_file():
        return bundled
    return heritage_root.parent / "pdfkit"


def _converter():
    root = pdfkit_root()
    if not (root / "converter.py").is_file():
        raise RecognitionError("Распазнаванне цяпер недаступна.")
    root_text = str(root)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    import converter

    return converter


def _root(data_dir: Path, user_id: int) -> Path:
    return data_dir / "pdf-recognition" / str(user_id)


def _job_dir(data_dir: Path, user_id: int, job_id: str) -> Path:
    return _root(data_dir, user_id) / job_id


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.isoformat()


def _parsed(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def safe_pdf_name(filename: str) -> str:
    name = Path(filename or "").name.replace("\x00", "").strip()
    if not name or name in {".", ".."}:
        name = "document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name[:180]


def automatic_profile(page_count: int) -> dict:
    """Example-profile columns applied to every page of an uploaded PDF."""
    return {
        "fund": "0",
        "expected_last_case": 1,
        "columns": {
            "case": [0.06, 0.15],
            "title": [0.26, 0.6],
            "start": [0.6, 0.7],
            "end": [0.7, 0.8],
        },
        "pages": [{"page": number} for number in range(1, page_count + 1)],
    }


def _page_count(data: bytes) -> int:
    if b"%PDF-" not in data[:1024]:
        raise RecognitionError("Гэта не PDF. Загрузіце файл PDF.")
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise RecognitionError("PDF зачынены паролем. Загрузіце файл без пароля.")
        count = len(reader.pages)
    except RecognitionError:
        raise
    except (PdfReadError, OSError, ValueError) as exc:
        raise RecognitionError("Файл не адкрываецца як PDF.") from exc
    if count < 1:
        raise RecognitionError("У PDF няма старонак.")
    return count


def _draft_rows(draft: dict) -> list[dict]:
    rows = []
    for source in draft.get("rows", []):
        if not isinstance(source, dict):
            continue
        page = source.get("page")
        if type(page) is not int or page < 1:
            continue
        quantity = source.get("quantity")
        rows.append(
            {
                "page": page,
                "case": str(source.get("case") or ""),
                "title": str(source.get("title") or ""),
                "start": str(source.get("start") or ""),
                "end": str(source.get("end") or ""),
                "quantity": "" if quantity is None else str(quantity),
                "note": str(source.get("note") or ""),
            }
        )
    return rows


def recognize(data_dir: Path, user_id: int, filename: str, data: bytes) -> str:
    if len(data) > MAX_PDF_BYTES:
        raise RecognitionError("Файл большы за 50 МБ. Загрузіце PDF меншага памеру.")
    page_count = _page_count(data)
    job_id = uuid.uuid4().hex
    folder = _job_dir(data_dir, user_id, job_id)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        pdf_path = folder / "source.pdf"
        pdf_path.write_bytes(data)
        profile_path = folder / "profile.json"
        _write_json(profile_path, automatic_profile(page_count))
        work = folder / "work"
        _converter().scan(str(pdf_path), str(profile_path), str(work))
        if _read_json(work / "draft.json") is None:
            raise RecognitionError("Распазнаванне не вярнула табліцу.")
        _write_json(
            folder / "meta.json",
            {
                "id": job_id,
                "name": safe_pdf_name(filename),
                "created_at": _stamp(_now()),
                "saved_at": None,
                "page_count": page_count,
                "pdf_present": True,
            },
        )
    except RecognitionError:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None)
        logging.exception("pdf recognition failed: %s", detail or exc)
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(exc, ValueError) and str(exc).strip():
            raise RecognitionError(str(exc).strip()) from exc
        raise RecognitionError("Не ўдалося распазнаць PDF. Праверце файл і паўтарыце загрузку.") from exc
    return job_id


def _load(data_dir: Path, user_id: int, job_id: str) -> dict | None:
    if not _JOB_ID.fullmatch(job_id):
        return None
    folder = _job_dir(data_dir, user_id, job_id)
    meta = _read_json(folder / "meta.json")
    if meta is None or meta.get("id") != job_id:
        return None
    created_at = _parsed(meta.get("created_at")) or _now()
    saved_at = _parsed(meta.get("saved_at"))
    table = _read_json(folder / "table.json")
    if table is not None and isinstance(table.get("rows"), list):
        rows = [row for row in table["rows"] if isinstance(row, dict)]
        saved = True
    else:
        draft = _read_json(folder / "work" / "draft.json") or {}
        rows = _draft_rows(draft)
        saved = False
        saved_at = None
    page_count = meta.get("page_count")
    if type(page_count) is not int or page_count < 1:
        page_count = max((row.get("page", 1) for row in rows if isinstance(row.get("page"), int)), default=1)
    pdf_present = bool(meta.get("pdf_present")) and (folder / "source.pdf").is_file()
    return {
        "id": job_id,
        "name": str(meta.get("name") or "document.pdf"),
        "created_at": created_at,
        "saved_at": saved_at,
        "page_count": page_count,
        "pdf_present": pdf_present,
        "saved": saved,
        "rows": rows,
        "dir": folder,
    }


def get_job(data_dir: Path, user_id: int, job_id: str) -> dict | None:
    return _load(data_dir, user_id, job_id)


def list_jobs(data_dir: Path, user_id: int) -> list[dict]:
    root = _root(data_dir, user_id)
    if not root.is_dir():
        return []
    jobs = []
    for path in root.iterdir():
        job = _load(data_dir, user_id, path.name)
        if job is not None and job["saved"]:
            jobs.append(job)
    jobs.sort(key=lambda job: job["saved_at"] or job["created_at"], reverse=True)
    return jobs


def pages_of(job: dict) -> list[dict]:
    grouped: dict[int, list[dict]] = {number: [] for number in range(1, job["page_count"] + 1)}
    for row in job["rows"]:
        page = row.get("page")
        if type(page) is not int:
            continue
        grouped.setdefault(page, []).append(row)
    numbers = list(range(1, job["page_count"] + 1))
    numbers.extend(number for number in sorted(grouped) if number not in numbers)
    return [
        {
            "number": number,
            "rows": grouped.get(number, []),
            "image": job["pdf_present"] and page_image(job, number) is not None,
        }
        for number in numbers
    ]


def page_image(job: dict, page: int) -> Path | None:
    if not job["pdf_present"] or page < 1:
        return None
    draft = _read_json(job["dir"] / "work" / "draft.json") or {}
    relative = None
    for row in draft.get("rows", []):
        if isinstance(row, dict) and row.get("page") == page and row.get("page_image"):
            relative = str(row["page_image"])
            break
    if not relative:
        return None
    root = (job["dir"] / "work").resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".png" or not path.is_file():
        return None
    return path


def rows_from_form(
    pages: list[str],
    cases: list[str],
    titles: list[str],
    starts: list[str],
    ends: list[str],
    quantities: list[str],
    notes: list[str],
    page_count: int,
) -> list[dict]:
    columns = (pages, cases, titles, starts, ends, quantities, notes)
    width = len(cases)
    if width == 0 or any(len(column) != width for column in columns):
        raise RecognitionError("Табліца прыйшла няпоўнай. Захавайце яе яшчэ раз.")
    rows = []
    for index in range(width):
        try:
            page = int(pages[index])
        except ValueError as exc:
            raise RecognitionError("Пазначце нумар старонкі лікам.") from exc
        if page < 1 or page > page_count:
            raise RecognitionError("Радок спасылаецца на старонку, якой няма ў PDF.")
        rows.append(
            {
                "page": page,
                "case": cases[index].strip()[:500],
                "title": titles[index].strip()[:4000],
                "start": starts[index].strip()[:40],
                "end": ends[index].strip()[:40],
                "quantity": quantities[index].strip()[:20],
                "note": notes[index].strip()[:4000],
            }
        )
    return rows


def save_table(data_dir: Path, user_id: int, job_id: str, rows: list[dict]) -> None:
    job = _load(data_dir, user_id, job_id)
    if job is None:
        raise RecognitionError("Распазнаванне не знойдзена.")
    saved_at = _stamp(_now())
    _write_json(job["dir"] / "table.json", {"rows": rows})
    meta = _read_json(job["dir"] / "meta.json") or {}
    meta["saved_at"] = saved_at
    _write_json(job["dir"] / "meta.json", meta)


def delete_pdf(data_dir: Path, user_id: int, job_id: str) -> None:
    job = _load(data_dir, user_id, job_id)
    if job is None:
        raise RecognitionError("Распазнаванне не знойдзена.")
    if not job["saved"]:
        raise RecognitionError("Спачатку захавайце табліцу. PDF выдаліцца пасля гэтага, табліца застанецца.")
    folder = job["dir"]
    source = folder / "source.pdf"
    if source.exists():
        source.unlink()
    cache = folder / "work" / "cache"
    if cache.exists():
        shutil.rmtree(cache)
    review = folder / "work" / "review.html"
    if review.exists():
        review.unlink()
    meta = _read_json(folder / "meta.json") or {}
    meta["pdf_present"] = False
    _write_json(folder / "meta.json", meta)


def workbook_bytes(job: dict) -> bytes:
    from openpyxl import Workbook

    literal = _converter().csv_literal
    book = Workbook()
    sheet = book.active
    sheet.title = "Таблица"
    sheet.append(_HEADERS)
    for row in job["rows"]:
        note = f"Стр. {row.get('page', '')}."
        extra = str(row.get("note") or "").strip()
        if extra:
            note = f"{note} {extra}"
        quantity = str(row.get("quantity") or "").strip()
        amount: int | str | None
        if quantity.isdigit() and int(quantity) > 0:
            amount = int(quantity)
        elif quantity:
            amount = literal(quantity)
        else:
            amount = None
        sheet.append(
            [
                literal(str(row.get("case") or "")),
                literal(str(row.get("title") or "")),
                literal(str(row.get("start") or "")),
                literal(str(row.get("end") or "")),
                amount,
                None,
                None,
                None,
                None,
                None,
                literal(note),
            ]
        )
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
