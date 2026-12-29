from __future__ import annotations

import asyncio
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import Response
from starlette.responses import FileResponse

from app.deps import require_user
from app.models import User
from app.services.pdf_recognition import (
    MAX_PDF_BYTES,
    RecognitionError,
    delete_pdf,
    get_job,
    list_jobs,
    page_image,
    pages_of,
    recognize,
    rows_from_form,
    safe_pdf_name,
    save_table,
    workbook_bytes,
)
from app.templating import redirect, render

router = APIRouter()


async def _upload_bytes(upload: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        block = await upload.read(1024 * 1024)
        if not block:
            break
        total += len(block)
        if total > MAX_PDF_BYTES:
            raise RecognitionError("Файл большы за 50 МБ. Загрузіце PDF меншага памеру.")
        chunks.append(block)
    return b"".join(chunks)


def _job_or_404(request: Request, user: User, job_id: str) -> dict:
    job = get_job(request.app.state.settings.data_dir, user.id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Распазнаванне не знойдзена.")
    return job


@router.get("/pdf")
def pdf_index(request: Request, user: User = Depends(require_user)):
    history = list_jobs(request.app.state.settings.data_dir, user.id)
    return render(
        request,
        "pdf_index.html",
        user=user,
        spaces=request.state.spaces,
        section="pdf",
        history=history,
    )


@router.post("/pdf")
async def pdf_upload(
    request: Request,
    user: User = Depends(require_user),
    pdf: UploadFile = File(...),
):
    data_dir = request.app.state.settings.data_dir
    try:
        data = await _upload_bytes(pdf)
        job_id = await asyncio.to_thread(
            recognize,
            data_dir,
            user.id,
            pdf.filename or "",
            data,
        )
    except RecognitionError as exc:
        return render(
            request,
            "pdf_index.html",
            status_code=400,
            user=user,
            spaces=request.state.spaces,
            section="pdf",
            history=list_jobs(data_dir, user.id),
            error=exc.message,
        )
    return redirect(request, f"/pdf/{job_id}")


@router.get("/pdf/{job_id}")
def pdf_job(request: Request, job_id: str, user: User = Depends(require_user)):
    job = _job_or_404(request, user, job_id)
    return render(
        request,
        "pdf_job.html",
        user=user,
        spaces=request.state.spaces,
        section="pdf",
        job=job,
        pages=pages_of(job),
    )


@router.post("/pdf/{job_id}/save")
def pdf_save(
    request: Request,
    job_id: str,
    user: User = Depends(require_user),
    page: list[str] = Form(...),
    case: list[str] = Form(...),
    title: list[str] = Form(...),
    start: list[str] = Form(...),
    end: list[str] = Form(...),
    quantity: list[str] = Form(...),
    note: list[str] = Form(...),
):
    job = _job_or_404(request, user, job_id)
    try:
        rows = rows_from_form(page, case, title, start, end, quantity, note, job["page_count"])
        save_table(request.app.state.settings.data_dir, user.id, job_id, rows)
    except RecognitionError as exc:
        return redirect(request, f"/pdf/{job_id}", exc.message, kind="error")
    return redirect(request, f"/pdf/{job_id}", "Табліца захавана.")


@router.get("/pdf/{job_id}/xlsx")
def pdf_xlsx(request: Request, job_id: str, user: User = Depends(require_user)):
    job = _job_or_404(request, user, job_id)
    if not job["saved"]:
        raise HTTPException(status_code=404, detail="Спачатку захавайце табліцу.")
    filename = safe_pdf_name(job["name"]).removesuffix(".pdf").removesuffix(".PDF") + ".xlsx"
    quoted = quote(filename)
    return Response(
        content=workbook_bytes(job),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename=\"table.xlsx\"; filename*=UTF-8''{quoted}"},
    )


@router.post("/pdf/{job_id}/delete-pdf")
def pdf_delete(request: Request, job_id: str, user: User = Depends(require_user)):
    _job_or_404(request, user, job_id)
    try:
        delete_pdf(request.app.state.settings.data_dir, user.id, job_id)
    except RecognitionError as exc:
        return redirect(request, f"/pdf/{job_id}", exc.message, kind="error")
    return redirect(request, f"/pdf/{job_id}", "PDF выдалены з сервера. Табліца захавана.")


@router.get("/pdf/{job_id}/pages/{page}")
def pdf_page(request: Request, job_id: str, page: int, user: User = Depends(require_user)):
    job = _job_or_404(request, user, job_id)
    if not job["pdf_present"]:
        raise HTTPException(status_code=404, detail="PDF выдалены з сервера.")
    image = page_image(job, page)
    if image is None:
        raise HTTPException(status_code=404, detail="Старонка не знойдзена.")
    return FileResponse(image, media_type="image/png")
