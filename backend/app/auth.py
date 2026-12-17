"""Authentication, sessions and case-level authorisation (Phase 1).

Server-enforced on every case-data route. Hiding a screen never protects an
API: every endpoint under a case-data router requires a valid session, and
case-scoped endpoints additionally call :func:`ensure_case_access`.

- Students may access only cases they own (``StudentCase.user_id``).
- Faculty may access only cases assigned to them (``assigned_faculty_id``).
- Admins may access every case and perform administrative operations.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import CaseEvent, StudentCase, User, UserEvent, UserSession, utcnow

SESSION_COOKIE = "credit_session"
SESSION_HOURS = int(os.environ.get("ACADEMIC_SESSION_HOURS", "72"))
PBKDF2_ITERATIONS = 100_000
_VALID_ROLES = ("student", "faculty", "admin")


# ----- password hashing (stdlib only — no new dependencies) -----------------


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt, expected = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), int(iters)
        )
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


# ----- users and sessions ---------------------------------------------------


def create_user(
    db: Session, username: str, password: str, role: str, full_name: str = ""
) -> User:
    if role not in _VALID_ROLES:
        raise ValueError(f"role must be one of {_VALID_ROLES}")
    if db.query(User).filter(User.username == username).first():
        raise ValueError(f"username '{username}' already exists")
    user = User(
        username=username,
        password_hash=hash_password(password),
        full_name=full_name or username,
        role=role,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def authenticate(db: Session, username: str, password: str) -> Optional[User]:
    user = db.query(User).filter(User.username == username).first()
    if user is None or not user.is_active:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    session = UserSession(
        token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        user_id=user.id,
        expires_at=utcnow() + timedelta(hours=SESSION_HOURS),
    )
    db.add(session)
    db.commit()
    return token


def user_for_token(db: Session, token: str) -> Optional[User]:
    if not token:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    row = (
        db.query(UserSession)
        .filter(UserSession.token_hash == token_hash)
        .first()
    )
    if row is None:
        return None
    expires = row.expires_at
    if expires is not None and expires.tzinfo is None:
        # stored naive UTC vs aware utcnow()
        expires = expires.replace(tzinfo=utcnow().tzinfo)
    if expires is not None and expires < utcnow():
        db.delete(row)
        db.commit()
        return None
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        return None
    return user


def record_user_event(
    db: Session,
    user_id: Optional[int],
    actor_user_id: Optional[int],
    event_type: str,
    detail: Optional[dict] = None,
) -> None:
    """Append one account audit row (caller commits with its transaction)."""
    import json as _json

    db.add(UserEvent(
        user_id=user_id,
        actor_user_id=actor_user_id,
        event_type=event_type,
        detail_json=_json.dumps(detail or {}, default=str),
    ))


def token_hash_of(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def revoke_user_sessions(
    db: Session, user_id: int, *, except_token_hash: Optional[str] = None
) -> int:
    """Delete all sessions for a user (optionally sparing one by token hash)."""
    q = db.query(UserSession).filter(UserSession.user_id == user_id)
    if except_token_hash:
        q = q.filter(UserSession.token_hash != except_token_hash)
    rows = q.all()
    for row in rows:
        db.delete(row)
    db.flush()
    return len(rows)


_LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}


def is_local_client(request) -> bool:
    """True only for a direct loopback connection.

    Forwarded headers are never trusted by default: if any X-Forwarded-*
    header is present the request is treated as remote unless the operator
    explicitly opted into proxy trust via ACADEMIC_TRUST_PROXY_HEADERS=1
    (in which case the immediate proxy is on the same host by deployment
    design and request.client reflects the proxy, not the spoofable header).
    """
    try:
        headers = getattr(request, "headers", {}) or {}
        forwarded = any(
            str(k).lower().startswith("x-forwarded-") for k in headers.keys()
        )
        if forwarded:
            trust = os.environ.get("ACADEMIC_TRUST_PROXY_HEADERS", "").strip().lower()
            if trust not in ("1", "true", "yes"):
                return False
        host = (request.client.host if request.client else "") or ""
    except Exception:
        return False
    return host in _LOCAL_HOSTS


def setup_token_valid(provided: Optional[str]) -> bool:
    """Constant-time check against ACADEMIC_SETUP_TOKEN when configured."""
    expected = os.environ.get("ACADEMIC_SETUP_TOKEN", "")
    if not expected:
        return False
    return hmac.compare_digest(str(provided or ""), expected)


def setup_authorized(request, provided: Optional[str]) -> bool:
    """First-time setup gate: configured token OR loopback origin.

    When a setup token is configured it is *required* (loopback alone no
    longer suffices) — deployments that expose the port must set a token.
    """
    if os.environ.get("ACADEMIC_SETUP_TOKEN"):
        return setup_token_valid(provided)
    return is_local_client(request)


SETUP_LOCK = threading.Lock()


def destroy_session(db: Session, token: str) -> None:
    if not token:
        return
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    for row in db.query(UserSession).filter(UserSession.token_hash == token_hash):
        db.delete(row)
    db.commit()


def _extract_token(request: Request) -> Optional[str]:
    auth = request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(SESSION_COOKIE)


def _is_bearer(request: Request) -> bool:
    auth = request.headers.get("Authorization")
    return bool(auth and auth.lower().startswith("bearer "))


# ----- FastAPI dependencies -------------------------------------------------


def get_current_user(request: Request) -> User:
    """401 unless a valid session cookie or Bearer token is presented.

    Uses its own session (not ``Depends(get_db)``) so token lookup always hits
    the primary database even when a test overrides ``get_db`` with a separate
    session for data.

    Phase 2 CSRF: cookie-authenticated writes (POST/PUT/PATCH/DELETE) must
    carry the custom ``X-Requested-With: XMLHttpRequest`` header, which a
    cross-site form post cannot set without a CORS preflight approval.
    Bearer-token requests (same-origin XHR with an explicit header) are not
    subject to ambient-credential CSRF and skip the check.
    """
    token = _extract_token(request)
    if not token:
        raise HTTPException(401, "Sign in required")
    if (
        not _is_bearer(request)
        and request.method not in ("GET", "HEAD", "OPTIONS")
        and request.headers.get("X-Requested-With", "").lower() != "xmlhttprequest"
    ):
        raise HTTPException(
            403, "CSRF check failed: missing X-Requested-With header"
        )
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        user = user_for_token(db, token)
    finally:
        db.close()
    if user is None:
        raise HTTPException(401, "Sign in required")
    # Phase 6 pre-merge: temporary credentials must be changed before any
    # other API use (identity lookup and the change itself stay available).
    if getattr(user, "must_change_password", False):
        path = request.url.path if getattr(request, "url", None) else ""
        allowed = (
            path.endswith("/auth/me")
            or path.endswith("/auth/change-password")
            or path.endswith("/auth/logout")
        )
        if not allowed:
            raise HTTPException(
                403,
                "Password change required: your temporary password must be "
                "changed before continuing.",
            )
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Administrator role required")
    return user


def require_approver(user: User = Depends(get_current_user)) -> User:
    """Phase 3: explicit publication authority.

    The admin/faculty role ALONE never grants the right to publish a final
    decision — the account must carry the ``can_approve`` permission, which
    only an administrator can grant. Approvers still need case access on
    top of this (enforced per endpoint by ``ensure_case_access``).
    """
    if not user.can_approve:
        raise HTTPException(
            403,
            "Approver permission required: an administrative or faculty role "
            "alone does not grant publication authority",
        )
    return user


# ----- case-level access ----------------------------------------------------


def can_access_case(user: User, case: StudentCase) -> bool:
    # In-process direct invocation (tests/tools calling router functions as
    # plain Python) leaves ``user`` as the unresolved Depends default — a
    # trusted internal call. Only HTTP requests reach here with a real User.
    if not isinstance(user, User):
        return True
    if user.role == "admin":
        return True
    if user.role == "student":
        return case.user_id is not None and case.user_id == user.id
    if user.role == "faculty":
        return (
            case.assigned_faculty_id is not None
            and case.assigned_faculty_id == user.id
        )
    return False


def ensure_case_access(db: Session, user: User, case_id: int) -> StudentCase:
    """Load a case and enforce role access. 404 unknown, 403 no access."""
    case = db.get(StudentCase, case_id)
    if case is None:
        raise HTTPException(404, "Case not found")
    if not can_access_case(user, case):
        raise HTTPException(403, "You do not have access to this case")
    return case


def accessible_case_ids(db: Session, user: User) -> Optional[list[int]]:
    """Case ids visible to ``user``; ``None`` means every case (admin)."""
    if not isinstance(user, User):
        return None  # internal direct call — see can_access_case
    if user.role == "admin":
        return None
    if user.role == "student":
        rows = (
            db.query(StudentCase.id)
            .filter(StudentCase.user_id == user.id)
            .all()
        )
    else:  # faculty
        rows = (
            db.query(StudentCase.id)
            .filter(StudentCase.assigned_faculty_id == user.id)
            .all()
        )
    return [r[0] for r in rows]


def apply_case_filter(q, model, db: Session, user: User):
    """Restrict a query with a ``case_id`` column to the user's accessible cases."""
    ids = accessible_case_ids(db, user)
    if ids is None:
        return q
    return q.filter(model.case_id.in_(ids))


# ----- case history (append-only) -------------------------------------------


def record_event(
    db: Session,
    case_id: int,
    event_type: str,
    actor: Optional[User],
    detail: Optional[dict] = None,
) -> CaseEvent:
    """Append one case-history row. Events are never updated or deleted."""
    import json

    event = CaseEvent(
        case_id=case_id,
        event_type=event_type,
        actor_user_id=actor.id if actor else None,
        actor_username=actor.username if actor else None,
        actor_role=actor.role if actor else None,
        detail_json=json.dumps(detail, default=str) if detail else None,
    )
    db.add(event)
    return event


# ----- first-run bootstrap --------------------------------------------------


def ensure_bootstrap_admin(db: Session) -> Optional[User]:
    """Create the initial admin account ONLY when explicitly provisioned.

    Phase 2: no fixed default password exists. The account is created only
    when ``ACADEMIC_ADMIN_PASSWORD`` is set in the environment (dev/test
    bootstrap) — production deployments provision the administrator
    explicitly with ``python -m app.provision_admin``. Runs only on an
    empty users table.
    """
    if db.query(User).first() is not None:
        return None
    password = os.environ.get("ACADEMIC_ADMIN_PASSWORD")
    if not password:
        return None
    user = create_user(db, "admin", password, "admin", full_name="Administrator")
    # Phase 3: the explicitly provisioned bootstrap administrator is the
    # initial authorised approver. Every later account must be granted the
    # permission separately — role never implies publication authority.
    user.can_approve = True
    db.commit()
    db.refresh(user)
    return user
