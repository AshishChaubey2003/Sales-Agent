from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.auth.dependencies import require_user
from app.auth.tokens import AuthenticatedUser

router = APIRouter(prefix="/auth", tags=["auth"])


class MeOut(BaseModel):
    issuer: str
    subject: str


@router.get("/me")
def me(user: Annotated[AuthenticatedUser, Depends(require_user)]) -> MeOut:
    """Token sahi hai ya nahi, ye check karne ka endpoint. Database nahi chhoota."""
    return MeOut(issuer=user.issuer, subject=user.subject)
