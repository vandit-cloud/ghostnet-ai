import uuid

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.deps import require_roles
from app.models.enums import Role
from app.models.user import User
from app.schemas.auth import IssuedResetToken
from app.services import auth_service

router = APIRouter(prefix="/users", tags=["users"])


@router.post("/{user_id}/reset-password", response_model=IssuedResetToken, status_code=201)
def issue_password_reset(
    user_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_roles(Role.ADMIN)),
) -> IssuedResetToken:
    """Admin-only. Returns a single-use token the user redeems at
    POST /auth/reset-password. There is no mail service: hand it over
    out-of-band. It is not retrievable again."""
    token, expires_at = auth_service.issue_password_reset(db, admin, user_id, request)
    return IssuedResetToken(token=token, expires_at=expires_at)
