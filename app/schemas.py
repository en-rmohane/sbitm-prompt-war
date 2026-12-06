import re
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, EmailStr, Field, field_validator, model_validator


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class RegisterSchema(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: str = Field(min_length=7, max_length=25)
    college: str = Field(min_length=2, max_length=200)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("name", "college", mode="before")
    @classmethod
    def _strip_text(cls, v: str) -> str:
        if not isinstance(v, str):
            raise ValueError("Must be a string.")
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v

    @field_validator("phone", mode="before")
    @classmethod
    def _validate_phone(cls, v: str) -> str:
        if not isinstance(v, str):
            raise ValueError("Phone must be a string.")
        cleaned = v.strip()
        if not re.fullmatch(r"[+\d][\d\s\-().]{6,24}", cleaned):
            raise ValueError("Invalid phone number format.")
        return cleaned


class LoginSchema(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v


class TeamMemberInput(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Member name is required.")
        return v.strip()

    @field_validator("email", mode="before")
    @classmethod
    def _normalize_email(cls, v: str) -> str:
        return v.strip().lower() if isinstance(v, str) else v


class TeamCreateSchema(BaseModel):
    team_name: str = Field(min_length=2, max_length=100)
    # Up to 3 additional members; leader is auto-added (total team size 1-4).
    members: list[TeamMemberInput] = Field(default_factory=list, max_length=3)

    @field_validator("team_name", mode="before")
    @classmethod
    def _strip_team_name(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Team name is required.")
        return re.sub(r"\s+", " ", v.strip())

    @model_validator(mode="after")
    def _check_unique_member_emails(self) -> "TeamCreateSchema":
        seen: set[str] = set()
        for m in self.members:
            if m.email in seen:
                raise ValueError(f"Duplicate member email: {m.email}")
            seen.add(m.email)
        return self


class TeamUpdateSchema(BaseModel):
    team_name: str | None = Field(default=None, min_length=2, max_length=100)
    members: list[TeamMemberInput] | None = Field(default=None, max_length=3)

    @field_validator("team_name", mode="before")
    @classmethod
    def _strip_team_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Team name cannot be blank.")
        return re.sub(r"\s+", " ", v.strip())

    @model_validator(mode="after")
    def _check_unique_member_emails(self) -> "TeamUpdateSchema":
        if self.members is not None:
            seen: set[str] = set()
            for m in self.members:
                if m.email in seen:
                    raise ValueError(f"Duplicate member email: {m.email}")
                seen.add(m.email)
        return self


RoundTypeLiteral = Literal["text_only", "image_to_prompt", "prompt_with_image"]


class RoundCreateSchema(BaseModel):
    title: str = Field(min_length=2, max_length=150)
    description: str = Field(min_length=2, max_length=10000)
    starts_at: datetime
    ends_at: datetime
    max_prompt_length: int = Field(default=2000, ge=50, le=20000)
    round_type: RoundTypeLiteral
    is_active: bool = True
    leaderboard_enabled: bool = False

    @field_validator("title", "description", mode="before")
    @classmethod
    def _strip_fields(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Field cannot be empty.")
        return v.strip()

    @field_validator("starts_at", "ends_at", mode="after")
    @classmethod
    def _normalize_dt(cls, v: datetime) -> datetime:
        return _ensure_utc(v)

    @model_validator(mode="after")
    def _validate_window(self) -> "RoundCreateSchema":
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at must be strictly after starts_at.")
        return self


class RoundUpdateSchema(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=150)
    description: str | None = Field(default=None, min_length=2, max_length=10000)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    max_prompt_length: int | None = Field(default=None, ge=50, le=20000)
    round_type: RoundTypeLiteral | None = None
    is_active: bool | None = None
    leaderboard_enabled: bool | None = None

    @field_validator("title", "description", mode="before")
    @classmethod
    def _strip_optional(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Field cannot be empty.")
        return v.strip()

    @field_validator("starts_at", "ends_at", mode="after")
    @classmethod
    def _normalize_dt(cls, v: datetime | None) -> datetime | None:
        return _ensure_utc(v) if v is not None else None


class SubmissionInputSchema(BaseModel):
    round_id: int = Field(gt=0)
    prompt_text: str = Field(min_length=1, max_length=20000)

    @field_validator("prompt_text", mode="before")
    @classmethod
    def _strip_prompt(cls, v: str) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("prompt_text cannot be empty.")
        return v.strip()


class DisqualifySchema(BaseModel):
    is_disqualified: bool = True
    reason: str | None = Field(default=None, max_length=500)


class ScoreSubmissionSchema(BaseModel):
    score: int = Field(ge=0, le=10000)
