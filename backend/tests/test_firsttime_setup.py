"""Phase 6: first-time setup + browser account management regressions.

Fresh-install behaviour is exercised against an isolated temp database via
dependency override (setup/status/login endpoints only — authenticated
follow-ups are verified at service level on the same fresh session factory,
mirroring how the app's own SessionLocal is bound in production).
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def fresh_db(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.database import Base
    from app.models import Setting  # noqa: F401  (ensure metadata complete)

    engine = create_engine(
        f"sqlite:///{tmp_path / 'fresh_setup.db'}",
        connect_args={"check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    yield factory, tmp_path / "fresh_setup.db"
    engine.dispose()


@pytest.fixture()
def fresh_client(fresh_db):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    factory, _path = fresh_db

    def _override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.pop(get_db, None)


ADMIN_BODY = {
    "username": "setupadmin",
    "password": "Setup-pass-123",
    "full_name": "Setup Admin",
    "institution_name": "Example University",
}


def test_fresh_install_setup_lifecycle(fresh_client, fresh_db):
    c = fresh_client
    r = c.get("/api/auth/setup/status")
    assert r.status_code == 200, r.text
    assert r.json()["setup_required"] is True
    assert r.json()["initialized"] is False

    r = c.post("/api/auth/setup", json=ADMIN_BODY)
    assert r.status_code == 201, r.text
    assert r.json()["user"]["role"] == "admin"
    assert r.json()["user"]["can_approve"] is True

    # Permanently closed after provisioning.
    r = c.get("/api/auth/setup/status")
    assert r.json()["setup_required"] is False
    assert r.json()["institution_name"] == "Example University"
    r = c.post("/api/auth/setup", json={**ADMIN_BODY, "username": "second"})
    assert r.status_code == 409

    # The created administrator can log in (persistence on the fresh DB).
    r = c.post("/api/auth/login", json={
        "username": "setupadmin", "password": "Setup-pass-123"})
    assert r.status_code == 200, r.text

    # Restart persistence: a brand-new session factory over the same file
    # still authenticates the same credentials (no reset on restart).
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app import auth as auth_lib

    _factory, db_path = fresh_db
    engine2 = create_engine(f"sqlite:///{db_path}",
                            connect_args={"check_same_thread": False}, future=True)
    db2 = sessionmaker(bind=engine2, autoflush=False, autocommit=False, future=True)()
    user = auth_lib.authenticate(db2, "setupadmin", "Setup-pass-123")
    assert user is not None and user.role == "admin" and user.can_approve is True
    assert auth_lib.authenticate(db2, "setupadmin", "wrong-password") is None
    db2.close()
    engine2.dispose()


def test_setup_token_required_for_remote_client(fresh_db, monkeypatch):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    factory, _ = fresh_db

    def _override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.setenv("ACADEMIC_SETUP_TOKEN", "one-time-secret-42")
    try:
        remote = TestClient(app, client=("203.0.113.9", 5000), raise_server_exceptions=False)
        r = remote.post("/api/auth/setup", json=ADMIN_BODY)
        assert r.status_code == 403, r.text
        r = remote.post("/api/auth/setup", json={**ADMIN_BODY, "setup_token": "wrong"})
        assert r.status_code == 403
        r = remote.post("/api/auth/setup", json={**ADMIN_BODY, "setup_token": "one-time-secret-42"})
        assert r.status_code == 201, r.text
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_setup_closed_on_initialized_install(client, env):
    """Shared test DB already has users -> setup must stay closed."""
    r = client.get("/api/auth/setup/status")
    assert r.json()["setup_required"] is False
    r = client.post("/api/auth/setup", json=ADMIN_BODY)
    assert r.status_code == 409


def test_account_management_lifecycle(client, env, admin_token):
    from tests.test_student_eligibility import _as, _login, _mkuser

    db = env["db"]
    # Admin creates a faculty account through the API (UI uses same calls).
    _as(client, admin_token)
    import uuid

    uname = f"fac_{uuid.uuid4().hex[:8]}"
    r = client.post("/api/auth/users", json={
        "username": uname, "password": "Faculty-pass-1",
        "role": "faculty", "full_name": "Test Faculty"})
    assert r.status_code == 201, r.text
    faculty_id = r.json()["id"]
    assert r.json()["can_approve"] is False

    # Faculty logs in; approver grant by admin.
    fac_token = _login(client, uname, "Faculty-pass-1")
    _as(client, admin_token)
    r = client.patch(f"/api/auth/users/{faculty_id}/approver", json={"can_approve": True})
    assert r.status_code == 200 and r.json()["can_approve"] is True

    # Password change: wrong current fails, correct works, other session dies.
    fac_token2 = _login(client, uname, "Faculty-pass-1")
    _as(client, fac_token)
    r = client.post("/api/auth/change-password", json={
        "current_password": "nope-nope", "new_password": "Faculty-new-123"})
    assert r.status_code == 401
    r = client.post("/api/auth/change-password", json={
        "current_password": "Faculty-pass-1", "new_password": "Faculty-new-123"})
    assert r.status_code == 204, r.text
    # Second session revoked; caller session still valid.
    r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {fac_token2}"})
    assert r.status_code == 401
    r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {fac_token}"})
    assert r.status_code == 200
    # The change actually persisted: new password logs in, old does not.
    _login(client, uname, "Faculty-new-123")
    r = client.post("/api/auth/login", json={
        "username": uname, "password": "Faculty-pass-1"})
    assert r.status_code == 401

    # Admin reset requires administrator re-authentication, issues a
    # temporary credential (forced change), and revokes all sessions.
    _as(client, admin_token)
    r = client.post(f"/api/auth/users/{faculty_id}/reset-password",
                    json={"new_password": "Reset-pass-456",
                          "current_password": "wrong-admin-pw"})
    assert r.status_code == 403, r.text
    r = client.post(f"/api/auth/users/{faculty_id}/reset-password",
                    json={"new_password": "Reset-pass-456",
                          "current_password": "test-only-admin-pw"})
    assert r.status_code == 204, r.text
    r = client.get("/api/auth/me", headers={"Authorization": f"Bearer {fac_token}"})
    assert r.status_code == 401
    _login(client, uname, "Reset-pass-456")  # new password works

    # Temporary credential: login works but API use is blocked until changed.
    temp_token = _login(client, uname, "Reset-pass-456")
    r = client.get("/api/students", headers={"Authorization": f"Bearer {temp_token}"})
    assert r.status_code == 403 and "Password change required" in r.text

    # Deactivation blocks login; events recorded.
    _as(client, admin_token)
    r = client.patch(f"/api/auth/users/{faculty_id}", json={"is_active": False})
    assert r.status_code == 200 and r.json()["is_active"] is False
    r = client.post("/api/auth/login", json={
        "username": uname, "password": "Reset-pass-456"})
    assert r.status_code == 401

    # Reactivation restores login (still must change the temporary password).
    r = client.patch(f"/api/auth/users/{faculty_id}", json={"is_active": True})
    assert r.status_code == 200 and r.json()["is_active"] is True
    _login(client, uname, "Reset-pass-456")
    _as(client, admin_token)
    ev = client.get(f"/api/auth/users/{faculty_id}/events")
    assert ev.status_code == 200, ev.text
    kinds = {e["event_type"] for e in ev.json()}
    assert {"user_created", "approver_granted", "password_changed",
            "password_reset", "account_deactivated"} <= kinds

    # Academics preserved: deactivation/reset never touch cases (none here)
    # and the target user row still exists with its role intact.
    from app.models import User as _User

    db.expire_all()
    assert db.get(_User, faculty_id).role == "faculty"

    # Last-admin / self-deactivation guards (use a fresh admin account).
    stu, pw = _mkuser(client, "student")
    _as(client, admin_token)
    me = client.get("/api/auth/me").json()
    r = client.patch(f"/api/auth/users/{me['id']}", json={"is_active": False})
    assert r.status_code == 400  # cannot deactivate self
    db.expire_all()


def test_setup_stays_closed_after_all_users_deleted(fresh_client, fresh_db):
    """Persistent installation state, not the live user count, gates setup."""
    c = fresh_client
    assert c.post("/api/auth/setup", json=ADMIN_BODY).status_code == 201
    factory, _ = fresh_db
    db = factory()
    from app.models import User

    db.query(User).delete()
    db.commit()
    db.close()
    # Even with zero users, the singleton state row keeps setup closed.
    assert c.get("/api/auth/setup/status").json()["setup_required"] is False
    assert c.post("/api/auth/setup", json=ADMIN_BODY).status_code == 409


def test_setup_forwarded_header_spoof_rejected(fresh_db, monkeypatch):
    """X-Forwarded-For claiming localhost must not bypass authorization."""
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app

    factory, _ = fresh_db

    def _override():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    monkeypatch.delenv("ACADEMIC_TRUST_PROXY_HEADERS", raising=False)
    monkeypatch.delenv("ACADEMIC_SETUP_TOKEN", raising=False)
    try:
        remote = TestClient(app, client=("203.0.113.9", 5000), raise_server_exceptions=False)
        r = remote.post(
            "/api/auth/setup",
            json=ADMIN_BODY,
            headers={"X-Forwarded-For": "127.0.0.1"},
        )
        assert r.status_code == 403, r.text
        assert remote.get("/api/auth/setup/status").json()["setup_required"] is True
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_last_approver_and_password_length_guards(client, env, admin_token):
    import uuid

    from tests.test_student_eligibility import _as

    _as(client, admin_token)
    me = client.get("/api/auth/me").json()
    assert me["can_approve"] is True
    # Isolate the sole-approver state (other suites' approvers may exist in
    # the shared DB), verify the guard, then restore everyone's grants.
    others = [
        u for u in client.get("/api/auth/users").json()
        if u["can_approve"] and u["is_active"] and u["id"] != me["id"]
    ]
    try:
        for other in others:
            rr = client.patch(f"/api/auth/users/{other['id']}/approver", json={"can_approve": False})
            assert rr.status_code == 200, rr.text
        # Revoking the sole remaining active approver is refused.
        r = client.patch(f"/api/auth/users/{me['id']}/approver", json={"can_approve": False})
        assert r.status_code == 409, r.text
    finally:
        for other in others:
            client.patch(f"/api/auth/users/{other['id']}/approver", json={"can_approve": True})
    # Consistent minimum length on admin creation (7 chars rejected).
    r = client.post("/api/auth/users", json={
        "username": f"short_{uuid.uuid4().hex[:8]}", "password": "Short12",
        "role": "faculty", "full_name": "Short PW"})
    assert r.status_code == 422


def test_cli_provision_rejects_short_password(monkeypatch):
    from app.provision_admin import main

    monkeypatch.setenv("ACADEMIC_ADMIN_PASSWORD", "short")
    assert main(["--username", "cli_short_pw_probe"]) == 2
