from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict

from app.auth.dependencies import get_current_profile
from app.models import Profile

router = APIRouter(prefix="/auth", tags=["auth"])


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    verified_phone: Optional[str]
    phone_verified_at: Optional[datetime]
    role: str


@router.get("/me", response_model=ProfileResponse)
def read_current_profile(
    response: Response,
    profile: Profile = Depends(get_current_profile),
) -> Profile:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    return profile
