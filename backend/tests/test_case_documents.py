"""Case document uploads: role gating, validation, append-only storage.

Covers the UI-upload feature set:
- student/faculty/admin attach marksheet + evidence files to cases they may
  access (own / assigned / any), denied otherwise;
- extension + content-type + magic-byte validation, 10 MB cap, traversal
  safety, doc_type allowlist;
- downloads stream through the API behind the same access check;
- curriculum PDF upload is admin-only and feeds the discovery import.
"""
from __future__ import annotations

import uuid

import pymupdf
import pytest


# ----- helpers ---------------------------------------------------------------


def _mkuser(client, role: str) -> tuple[dict, str]:
    tag = uuid.uuid4().hex[:8]
    username = f"{role}_{tag}"
    password = f"pw-{tag}"
    r = client.post(
        "/api/auth/users",
        json={
            "username": username,
            "password": password,
            "role": role,
            "full_name": f"Doc Test {role} {tag}",
        },
    )
    assert r.status_code == 201, r.text
    from app.database import SessionLocal as _SL
    from app.models import User as _U

    _db = _SL()
    try:
        _u = _db.get(_U, r.json()["id"])
        _u.must_change_password = False
        _db.commit()
    finally:
        _db.close()
    return r.json(), password


def _login(client, username: str, password: str) -> str:
    r = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _as(client, token: str) -> None:
    client.headers["Authorization"] = f"Bearer {token}"


def _pdf_bytes(text: str = "test marksheet") -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    return doc.tobytes()


def _png_bytes() -> bytes:
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture()
def upload_root(tmp_path, monkeypatch):
    root = tmp_path / "uploads"
    monkeypatch.setattr("app.routers.documents.UPLOAD_ROOT", root)
    return root


def _owned_case(env, *, student_id=None, faculty_id=None):
    case = env["make_case"]()
    case.user_id = student_id
    case.assigned_faculty_id = faculty_id
    env["db"].commit()
    return case


def _upload(client, case_id: int, name: str, data: bytes, mime="application/pdf", doc_type="marksheet"):
    return client.post(
        f"/api/cases/{case_id}/documents",
        files={"file": (name, data, mime)},
        data={"doc_type": doc_type},
    )


# ----- happy paths -----------------------------------------------------------


def test_student_uploads_marksheet_to_own_case(client, env, upload_root):
    stu, pw = _mkuser(client, "student")
    _as(client, _login(client, stu["username"], pw))
    case = _owned_case(env, student_id=stu["id"])

    r = _upload(client, case.id, "sem1-grade-card.pdf", _pdf_bytes())
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["doc_type"] == "marksheet"
    assert doc["original_filename"] == "sem1-grade-card.pdf"
    assert doc["uploaded_by"] == stu["id"]
    assert doc["sha256"] and doc["size_bytes"] > 0

    on_disk = list(upload_root.rglob("*.pdf"))
    assert len(on_disk) == 1

    listed = client.get(f"/api/cases/{case.id}/documents")
    assert listed.status_code == 200
    assert [d["id"] for d in listed.json()] == [doc["id"]]


def test_faculty_and_admin_upload_and_download(client, env, upload_root, admin_token):
    stu, stu_pw = _mkuser(client, "student")
    fac, fac_pw = _mkuser(client, "faculty")
    case = _owned_case(env, student_id=stu["id"], faculty_id=fac["id"])

    _as(client, _login(client, fac["username"], fac_pw))
    r = _upload(client, case.id, "evidence.png", _png_bytes(), mime="image/png", doc_type="evidence")
    assert r.status_code == 201, r.text
    doc_id = r.json()["id"]

    dl = client.get(f"/api/cases/{case.id}/documents/{doc_id}/download")
    assert dl.status_code == 200
    assert dl.content == _png_bytes()

    _as(client, admin_token)
    r2 = _upload(client, case.id, "admin-note.pdf", _pdf_bytes("admin"))
    assert r2.status_code == 201, r2.text


# ----- access control --------------------------------------------------------


def test_other_student_cannot_upload_or_download(client, env, upload_root):
    stu_a, pw_a = _mkuser(client, "student")
    stu_b, pw_b = _mkuser(client, "student")
    case = _owned_case(env, student_id=stu_a["id"])

    _as(client, _login(client, stu_a["username"], pw_a))
    doc = _upload(client, case.id, "mine.pdf", _pdf_bytes()).json()

    _as(client, _login(client, stu_b["username"], pw_b))
    assert _upload(client, case.id, "theirs.pdf", _pdf_bytes()).status_code == 403
    assert client.get(f"/api/cases/{case.id}/documents").status_code == 403
    assert client.get(f"/api/cases/{case.id}/documents/{doc['id']}/download").status_code == 403


def test_unassigned_faculty_denied(client, env, upload_root):
    fac, fac_pw = _mkuser(client, "faculty")
    case = _owned_case(env)
    _as(client, _login(client, fac["username"], fac_pw))
    assert _upload(client, case.id, "x.pdf", _pdf_bytes()).status_code == 403


def test_unauthenticated_denied(client, env, upload_root):
    case = _owned_case(env)
    client.headers.pop("Authorization", None)
    assert _upload(client, case.id, "x.pdf", _pdf_bytes()).status_code == 401


def test_unknown_case_and_document_404(client, env, upload_root, admin_token):
    _as(client, admin_token)
    assert _upload(client, 999999, "x.pdf", _pdf_bytes()).status_code == 404
    case = _owned_case(env)
    r = client.get(f"/api/cases/{case.id}/documents/999999/download")
    assert r.status_code == 404


# ----- validation ------------------------------------------------------------


def test_bad_extension_rejected(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    for name in ("evil.exe", "notes.txt", "noext"):
        r = _upload(client, case.id, name, _pdf_bytes())
        assert r.status_code == 400, (name, r.text)


def test_spoofed_content_rejected(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    # text bytes claiming to be a PNG
    r = _upload(client, case.id, "fake.png", b"not really a png at all", mime="image/png")
    assert r.status_code == 400
    # declared MIME mismatching the extension
    r = _upload(client, case.id, "semi.pdf", _png_bytes(), mime="image/png")
    assert r.status_code == 400


def test_bad_doc_type_rejected(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    r = _upload(client, case.id, "x.pdf", _pdf_bytes(), doc_type="transcript-v2")
    assert r.status_code == 400


def test_oversize_rejected(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    big = b"%PDF-1.4\n" + b"\x00" * (10 * 1024 * 1024)
    r = _upload(client, case.id, "big.pdf", big)
    assert r.status_code == 413


def test_empty_file_rejected(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    r = _upload(client, case.id, "empty.pdf", b"")
    assert r.status_code == 400


def test_traversal_filename_cannot_escape_case_dir(client, env, upload_root, admin_token):
    _as(client, admin_token)
    case = _owned_case(env)
    r = _upload(client, case.id, "../../evil.pdf", _pdf_bytes())
    assert r.status_code == 201, r.text
    stored = list(upload_root.rglob("*.pdf"))
    assert len(stored) == 1
    assert upload_root.resolve() in stored[0].resolve().parents
    # everything on disk lives under the uploads root
    assert not (upload_root.parent / "evil.pdf").exists()


# ----- curriculum upload -----------------------------------------------------


@pytest.fixture()
def curriculum_root(tmp_path, monkeypatch):
    root = tmp_path / "curriculum"
    monkeypatch.setattr(
        "app.services.curriculum_extraction.DEFAULT_CURRICULUM_ROOT", root
    )
    calls = []

    def fake_import(*, triggered_by="cli", force=False, only_year=None, session=None):
        calls.append(triggered_by)
        return []

    monkeypatch.setattr("app.routers.curriculum.import_all", fake_import)
    return root, calls


def test_curriculum_upload_admin_only_and_triggers_import(
    client, tmp_path, curriculum_root, admin_token
):
    root, calls = curriculum_root
    stu, stu_pw = _mkuser(client, "student")

    _as(client, _login(client, stu["username"], stu_pw))
    r = client.post(
        "/api/curriculum/upload",
        files={"file": ("curr.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert r.status_code == 403

    _as(client, admin_token)
    r = client.post(
        "/api/curriculum/upload",
        files={"file": ("B.Tech CSE 2027.pdf", _pdf_bytes(), "application/pdf")},
    )
    assert r.status_code == 200, r.text
    assert r.json()["saved_as"] == "B.Tech CSE 2027.pdf"
    assert calls == ["api-upload"]
    saved = list((root / "uploads").glob("*.pdf"))
    assert len(saved) == 1


def test_curriculum_upload_rejects_non_pdf(client, curriculum_root, admin_token):
    _as(client, admin_token)
    r = client.post(
        "/api/curriculum/upload",
        files={"file": ("notes.txt", _pdf_bytes(), "text/plain")},
    )
    assert r.status_code == 400
    r = client.post(
        "/api/curriculum/upload",
        files={"file": ("broken.pdf", b"definitely not a pdf", "application/pdf")},
    )
    assert r.status_code == 400
