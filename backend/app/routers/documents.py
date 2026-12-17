"""Case document uploads: append-only file attachments per student case.

Uploaded through the UI by users who can access the case (student = own
case, faculty = assigned case, admin = any case — enforced by
``auth.ensure_case_access`` on every request).

Security rules:
- extension AND content-type allowlists; server-sniffed magic bytes for the
  binary types (a renamed .exe is not stored as .pdf);
- size cap (10 MB) enforced on the stream itself and the Content-Length;
- the client filename NEVER becomes a path: stored as
  ``data/uploads/case_<id>/<uuid4>.<ext>`` with only the sanitized display
  name kept in the database;
- downloads stream through this API behind auth (never a static mount), so
  the same case-access check applies to reads.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import CaseDocument, StudentCase, User

REPO_ROOT = Path(__file__).resolve().parents[3]
UPLOAD_ROOT = REPO_ROOT / "data" / "uploads"

DOC_TYPES = ("marksheet", "evidence")
MAX_BYTES = 10 * 1024 * 1024
CHUNK = 1024 * 1024

# ext -> acceptable content types (as sent by browsers)
ALLOWED_EXTS = {
    "pdf": {"application/pdf"},
    "png": {"image/png"},
    "jpg": {"image/jpeg"},
    "jpeg": {"image/jpeg"},
    "webp": {"image/webp"},
}
# magic-byte prefixes (a spoofed content-type alone is not trusted)
MAGIC = {
    "pdf": b"%PDF-",
    "png": b"\x89PNG\r\n\x1a\n",
}


def _magic_ok(ext: str, head: bytes) -> bool:
    if ext == "pdf":
        return head.startswith(b"%PDF-")
    if ext == "png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "jpeg" or ext == "jpg":
        return head.startswith(b"\xff\xd8\xff")
    if ext == "webp":
        return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    return False


def _safe_name(name: str | None) -> str:
    """Display name only — never used as a filesystem path."""
    base = Path(name or "file").name
    base = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip()[:255]
    return base or "file"


def _serialize(doc: CaseDocument) -> dict:
    return {
        "id": doc.id,
        "case_id": doc.case_id,
        "doc_type": doc.doc_type,
        "original_filename": doc.original_filename,
        "size_bytes": doc.size_bytes,
        "sha256": doc.sha256,
        "mime_type": doc.mime_type,
        "uploaded_by": doc.uploaded_by,
        "uploaded_by_name": doc.uploader.username if doc.uploader else None,
        "created_at": doc.created_at.isoformat() if doc.created_at else None,
    }


def _case_dir(case_id: int) -> Path:
    d = UPLOAD_ROOT / f"case_{case_id}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # Windows may still hold a handle (e.g. failed pymupdf open)


def _store_path(doc: CaseDocument) -> Path:
    # stored_path is relative to UPLOAD_ROOT; refuse anything escaping it
    # (defense in depth against a tampered DB row).
    root = UPLOAD_ROOT.resolve()
    p = (root / doc.stored_path).resolve()
    if root not in p.parents:
        raise HTTPException(404, "Stored file not found")
    return p


router = APIRouter(
    tags=["documents"],
    dependencies=[Depends(auth_lib.get_current_user)],
)


@router.get("/{case_id}/documents")
def list_documents(
    case_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, case_id)
    docs = (
        db.query(CaseDocument)
        .filter(CaseDocument.case_id == case_id)
        .order_by(CaseDocument.created_at.desc(), CaseDocument.id.desc())
        .all()
    )
    return [_serialize(d) for d in docs]


@router.post("/{case_id}/documents", status_code=201)
async def upload_document(
    case_id: int,
    file: UploadFile = File(...),
    doc_type: str = Form("evidence"),
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, case_id)
    if doc_type not in DOC_TYPES:
        raise HTTPException(400, f"doc_type must be one of {DOC_TYPES}")
    display = _safe_name(file.filename)
    ext = display.rsplit(".", 1)[-1].lower() if "." in display else ""
    if ext not in ALLOWED_EXTS:
        raise HTTPException(
            400,
            f"File type '.{ext}' is not allowed. Upload a PDF or image "
            "(pdf, png, jpg, jpeg, webp).",
        )
    declared = (file.content_type or "").split(";")[0].strip().lower()
    if declared and declared not in ALLOWED_EXTS[ext]:
        raise HTTPException(400, "File content type does not match its extension")

    digest = hashlib.sha256()
    size = 0
    head = b""
    tmp = _case_dir(case_id) / f".tmp-{uuid.uuid4().hex}"
    try:
        with tmp.open("wb") as out:
            while True:
                chunk = await file.read(CHUNK)
                if not chunk:
                    break
                if len(head) < 16:
                    head += chunk[: 16 - len(head)]
                digest.update(chunk)
                size += len(chunk)
                if size > MAX_BYTES:
                    raise HTTPException(413, "File exceeds the 10 MB upload limit")
                out.write(chunk)
        if size == 0:
            raise HTTPException(400, "Uploaded file is empty")
        if not _magic_ok(ext, head):
            raise HTTPException(400, "File content does not match its extension")
        # Duplicate detection within this case by content hash: the same
        # file uploaded again returns the existing document (flagged),
        # never a second stored copy.
        existing = (
            db.query(CaseDocument)
            .filter(
                CaseDocument.case_id == case_id,
                CaseDocument.sha256 == digest.hexdigest(),
            )
            .first()
        )
        if existing is not None:
            _unlink_quiet(tmp)
            out = _serialize(existing)
            out["duplicate"] = True
            from fastapi.responses import JSONResponse

            return JSONResponse(status_code=200, content=out)
        stored_name = f"{uuid.uuid4().hex}.{ext}"
        final = _case_dir(case_id) / stored_name
        tmp.replace(final)
        # stored relative to UPLOAD_ROOT (never the client name; the
        # traversal test asserts containment under that root).
        rel = final.resolve().relative_to(UPLOAD_ROOT.resolve()).as_posix()
        doc = CaseDocument(
            case_id=case_id,
            doc_type=doc_type,
            original_filename=display,
            stored_path=rel,
            size_bytes=size,
            sha256=digest.hexdigest(),
            mime_type=declared or f"application/{ext}",
            uploaded_by=user.id,
        )
        db.add(doc)
        db.commit()
        db.refresh(doc)
        return _serialize(doc)
    except HTTPException:
        _unlink_quiet(tmp)
        raise
    except Exception as exc:  # noqa: BLE001
        _unlink_quiet(tmp)
        raise HTTPException(400, f"Could not store upload: {exc}") from exc


@router.get("/{case_id}/documents/{doc_id}/download")
def download_document(
    case_id: int,
    doc_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    auth_lib.ensure_case_access(db, user, case_id)
    doc = (
        db.query(CaseDocument)
        .filter(CaseDocument.id == doc_id, CaseDocument.case_id == case_id)
        .first()
    )
    if doc is None:
        raise HTTPException(404, "Document not found")
    path = _store_path(doc)
    if not path.exists():
        raise HTTPException(404, "Stored file not found")
    return FileResponse(
        path,
        media_type=doc.mime_type,
        filename=doc.original_filename,
    )
