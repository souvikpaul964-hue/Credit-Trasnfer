"""Sign-in, sign-out, current-user and account management (Phase 1)."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app import auth as auth_lib
from app.database import get_db
from app.models import User

router = APIRouter(tags=["auth"])


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserCreateIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    # Phase 6 pre-merge: one consistent minimum across every creation path.
    password: str = Field(min_length=8, max_length=256)
    role: str = Field(pattern=r"^(student|faculty|admin)$")
    full_name: str = Field(default="", max_length=255)


class UserOut(ORMModel):
    id: int
    username: str
    full_name: str
    role: str
    is_active: bool
    can_approve: bool = False
    must_change_password: bool = False
    created_at: datetime


class MeOut(BaseModel):
    id: int
    username: str
    full_name: str
    role: str
    can_approve: bool = False
    must_change_password: bool = False


class TokenOut(BaseModel):
    token: str
    user: MeOut


def _set_cookie(response: Response, token: str) -> None:
    # Phase 2: ACADEMIC_COOKIE_SECURE=1 marks the cookie Secure (HTTPS-only).
    # SameSite=Lax + HttpOnly stay on in every mode.
    secure = os.environ.get("ACADEMIC_COOKIE_SECURE", "").lower() in (
        "1",
        "true",
        "yes",
    )
    response.set_cookie(
        key=auth_lib.SESSION_COOKIE,
        value=token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=auth_lib.SESSION_HOURS * 3600,
        path="/",
    )


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    user = auth_lib.authenticate(db, body.username, body.password)
    if user is None:
        raise HTTPException(401, "Invalid username or password")
    token = auth_lib.create_session(db, user)
    _set_cookie(response, token)
    return TokenOut(
        token=token,
        user=MeOut(
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            can_approve=user.can_approve,
            must_change_password=getattr(user, "must_change_password", False),
        ),
    )


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = auth_lib._extract_token(request)
    if token:
        auth_lib.destroy_session(db, token)
    response.delete_cookie(key=auth_lib.SESSION_COOKIE, path="/")


@router.get("/me", response_model=MeOut)
def me(user: User = Depends(auth_lib.get_current_user)):
    return MeOut(
        id=user.id,
        username=user.username,
        full_name=user.full_name,
        role=user.role,
        can_approve=user.can_approve,
        must_change_password=getattr(user, "must_change_password", False),
    )


@router.get("/users", response_model=list[UserOut])
def list_users(
    db: Session = Depends(get_db),
    _: User = Depends(auth_lib.require_admin),
    role: Optional[str] = None,
):
    q = db.query(User)
    if role:
        q = q.filter(User.role == role)
    return q.order_by(User.id).all()


class RegisterIn(BaseModel):
    """Student self-signup. Role is forced to student server-side — the
    payload can never create faculty/admin accounts (those stay
    admin-provisioned)."""

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=256)
    full_name: str = Field(default="", max_length=255)


@router.post("/register", response_model=TokenOut, status_code=201)
def register(body: RegisterIn, response: Response, db: Session = Depends(get_db)):
    try:
        user = auth_lib.create_user(
            db, body.username.strip(), body.password, "student", body.full_name
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    auth_lib.record_user_event(db, user.id, user.id, "user_registered", {"role": "student"})
    db.commit()
    token = auth_lib.create_session(db, user)
    _set_cookie(response, token)
    return TokenOut(
        token=token,
        user=MeOut(
            id=user.id,
            username=user.username,
            full_name=user.full_name,
            role=user.role,
            can_approve=user.can_approve,
            must_change_password=getattr(user, "must_change_password", False),
        ),
    )


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    body: UserCreateIn,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    try:
        user = auth_lib.create_user(
            db, body.username, body.password, body.role, body.full_name
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    # Admin-issued initial credentials are temporary: force change at login.
    user.must_change_password = True
    auth_lib.record_user_event(
        db, user.id, actor.id, "user_created", {"role": user.role}
    )
    db.commit()
    db.refresh(user)
    return user


class ApproverGrantIn(BaseModel):
    can_approve: bool = True


@router.patch("/users/{user_id}/approver", response_model=UserOut)
def set_approver(
    user_id: int,
    body: ApproverGrantIn,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    """Phase 3: grant or revoke explicit publication authority.

    Only an administrator may grant the approver permission; the target
    account's role is irrelevant (role alone never implies authority).
    """
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    if not body.can_approve and target.can_approve and target.is_active:
        approvers = (
            db.query(User)
            .filter(User.can_approve.is_(True), User.is_active.is_(True))
            .count()
        )
        if approvers <= 1:
            raise HTTPException(409, "Cannot revoke the last active approver")
    target.can_approve = bool(body.can_approve)
    auth_lib.record_user_event(
        db, target.id, actor.id,
        "approver_granted" if target.can_approve else "approver_revoked", {},
    )
    db.commit()
    db.refresh(target)
    return target


# ----- Phase 6: first-time setup + browser account management --------------


class SetupIn(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=256)
    full_name: str = Field(default="", max_length=255)
    institution_name: str = Field(default="", max_length=255)
    setup_token: Optional[str] = Field(default=None, max_length=256)


def _institution_name(db: Session) -> Optional[str]:
    try:
        from app.models import Setting

        row = db.get(Setting, "institution_name")
        if row is None:
            return None
        import json as _json

        val = _json.loads(row.value_json or '""')
        return str(val) if val else None
    except Exception:
        return None


@router.get("/setup/status")
def setup_status(db: Session = Depends(get_db)):
    """True only on a genuinely uninitialized install.

    Persistent installation state (singleton `installation_state` row) —
    not merely the current user count — decides: once setup has completed
    (or any account was provisioned by other means), setup stays closed
    even if every user row were later deleted. Legacy installs with users
    but no state row are sealed on first status check (idempotent backfill).
    """
    from app.models import InstallationState

    state_row = db.get(InstallationState, 1)
    has_users = db.query(User).first() is not None
    if state_row is None and has_users:
        try:
            db.add(InstallationState(id=1))
            db.commit()
            state_row = db.get(InstallationState, 1)
        except Exception:
            db.rollback()
            state_row = db.get(InstallationState, 1)
    initialized = state_row is not None or has_users
    return {
        "setup_required": not initialized,
        "initialized": initialized,
        "institution_name": _institution_name(db),
    }


@router.post("/setup", response_model=TokenOut, status_code=201)
def first_time_setup(
    body: SetupIn,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    """Create the initial administrator on an uninitialized install only.

    Eligibility (zero users) is re-checked under a lock so concurrent
    requests cannot create two initial administrators; authorization is
    the configured one-time setup token (required when set) or a loopback
    origin. Once any account exists this endpoint is permanently closed —
    recovery for installs with missing/deactivated admins stays with the
    CLI provisioning path, never this public-ish setup.
    """
    with auth_lib.SETUP_LOCK:
        from app.models import InstallationState

        if db.get(InstallationState, 1) is not None or db.query(User).first() is not None:
            raise HTTPException(409, "Setup already completed for this installation")
        if not auth_lib.setup_authorized(request, body.setup_token):
            raise HTTPException(
                403,
                "First-time setup requires a valid setup token or a local "
                "connection. Set ACADEMIC_SETUP_TOKEN or open setup from "
                "the machine running the application.",
            )
        username = body.username.strip()
        if db.query(User).filter(User.username == username).first():
            raise HTTPException(400, f"username '{username}' already exists")
        # Single transaction incl. the singleton state row: its PK enforces
        # one-time setup across processes (loser gets an IntegrityError).
        user = User(
            username=username,
            password_hash=auth_lib.hash_password(body.password),
            full_name=body.full_name or username,
            role="admin",
            can_approve=True,
        )
        db.add(user)
        db.add(InstallationState(id=1))
        try:
            db.flush()
        except Exception:
            db.rollback()
            raise HTTPException(409, "Setup already completed for this installation")
        if (body.institution_name or "").strip():
            import json as _json

            from app.models import Setting

            row = db.get(Setting, "institution_name")
            if row is None:
                db.add(Setting(
                    key="institution_name",
                    value_json=_json.dumps(body.institution_name.strip()),
                    description="Institution configured during first-time setup",
                    is_illustrative_default=False,
                ))
            else:
                row.value_json = _json.dumps(body.institution_name.strip())
                row.is_illustrative_default = False
        auth_lib.record_user_event(db, user.id, user.id, "setup_completed", {"role": "admin"})
        auth_lib.record_user_event(db, user.id, user.id, "user_created", {"role": "admin", "via": "setup"})
        db.commit()
        token = auth_lib.create_session(db, user)
        _set_cookie(response, token)
        return TokenOut(
            token=token,
            user=MeOut(
                id=user.id, username=user.username, full_name=user.full_name,
                role=user.role, can_approve=user.can_approve,
                must_change_password=getattr(user, "must_change_password", False),
            ),
        )


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


@router.post("/change-password", status_code=204)
def change_password(
    body: ChangePasswordIn,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(auth_lib.get_current_user),
):
    """Self-service password change; other sessions are revoked."""
    if not auth_lib.verify_password(body.current_password, user.password_hash):
        raise HTTPException(401, "Current password is incorrect")
    # get_current_user uses its own session — reload in this request's
    # session or the assignment silently never persists.
    db_user = db.get(User, user.id)
    db_user.password_hash = auth_lib.hash_password(body.new_password)
    db_user.must_change_password = False
    auth_lib.record_user_event(db, user.id, user.id, "password_changed", {})
    token = auth_lib._extract_token(request)
    revoked = auth_lib.revoke_user_sessions(
        db, user.id,
        except_token_hash=auth_lib.token_hash_of(token) if token else None,
    )
    if revoked:
        auth_lib.record_user_event(
            db, user.id, user.id, "sessions_revoked", {"count": revoked, "via": "password_change"}
        )
    db.commit()
    return None


class UserPatchIn(BaseModel):
    is_active: Optional[bool] = None


@router.patch("/users/{user_id}", response_model=UserOut)
def patch_user(
    user_id: int,
    body: UserPatchIn,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    """Activate/deactivate an account (admin only)."""
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    if body.is_active is not None and bool(body.is_active) != bool(target.is_active):
        if not body.is_active:
            if target.id == actor.id:
                raise HTTPException(400, "You cannot deactivate your own account")
            if target.role == "admin":
                active_admins = (
                    db.query(User)
                    .filter(User.role == "admin", User.is_active.is_(True))
                    .count()
                )
                if active_admins <= 1:
                    raise HTTPException(409, "Cannot deactivate the last active administrator")
            if target.can_approve:
                approvers = (
                    db.query(User)
                    .filter(User.can_approve.is_(True), User.is_active.is_(True))
                    .count()
                )
                if approvers <= 1:
                    raise HTTPException(409, "Cannot deactivate the last active approver")
        target.is_active = bool(body.is_active)
        auth_lib.record_user_event(
            db, target.id, actor.id,
            "account_activated" if target.is_active else "account_deactivated", {},
        )
        if not target.is_active:
            revoked = auth_lib.revoke_user_sessions(db, target.id)
            if revoked:
                auth_lib.record_user_event(
                    db, target.id, actor.id, "sessions_revoked",
                    {"count": revoked, "via": "deactivation"},
                )
    db.commit()
    db.refresh(target)
    return target


class ResetPasswordIn(BaseModel):
    new_password: str = Field(min_length=8, max_length=256)
    # Re-authentication: the administrator must re-enter their own password.
    current_password: str = Field(min_length=1, max_length=256)


@router.post("/users/{user_id}/reset-password", status_code=204)
def reset_password(
    user_id: int,
    body: ResetPasswordIn,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    """Admin-authorized temporary reset; revokes every target session and
    forces a password change at next login."""
    if not auth_lib.verify_password(body.current_password, actor.password_hash):
        raise HTTPException(403, "Administrator re-authentication failed")
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    target.password_hash = auth_lib.hash_password(body.new_password)
    target.must_change_password = True
    auth_lib.record_user_event(db, target.id, actor.id, "password_reset", {})
    revoked = auth_lib.revoke_user_sessions(db, target.id)
    if revoked:
        auth_lib.record_user_event(
            db, target.id, actor.id, "sessions_revoked",
            {"count": revoked, "via": "password_reset"},
        )
    db.commit()
    return None


@router.post("/users/{user_id}/revoke-sessions")
def revoke_sessions(
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.require_admin),
):
    """Revoke every session of a user (sign them out everywhere)."""
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found")
    revoked = auth_lib.revoke_user_sessions(db, target.id)
    auth_lib.record_user_event(
        db, target.id, actor.id, "sessions_revoked", {"count": revoked, "via": "admin"}
    )
    db.commit()
    return {"revoked": revoked}


@router.get("/users/{user_id}/events")
def user_events(
    user_id: int,
    db: Session = Depends(get_db),
    actor: User = Depends(auth_lib.get_current_user),
):
    """Account audit history: the account owner or an administrator only."""
    if actor.role != "admin" and actor.id != user_id:
        raise HTTPException(403, "Account history is private")
    from app.models import UserEvent

    rows = (
        db.query(UserEvent)
        .filter(UserEvent.user_id == user_id)
        .order_by(UserEvent.id.desc())
        .limit(200)
        .all()
    )
    return [
        {
            "id": r.id,
            "event_type": r.event_type,
            "actor_user_id": r.actor_user_id,
            "detail": r.detail_json,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ]
