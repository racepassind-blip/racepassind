from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.payment_service import normalize_payment_reference


class RegistrationCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    ticket_id: UUID
    full_name: str | None = Field(default=None, max_length=160)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    date_of_birth: dt.date | None = None
    gender: str | None = Field(default=None, max_length=40)
    jersey_size: str | None = Field(default=None, max_length=20)
    emergency_contact: str | None = Field(default=None, max_length=160)
    team_name: str | None = Field(default=None, max_length=160)
    responses: dict[str, Any] = Field(default_factory=dict)
    selections: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_contact(self) -> "RegistrationCreateIn":
        full_name = self.full_name or self.responses.get("full_name")
        if not isinstance(full_name, str) or not full_name.strip():
            raise ValueError("Full name is required")
        email = self.email or self.responses.get("email") or self.responses.get("guardian_email")
        phone = self.phone or self.responses.get("phone") or self.responses.get("guardian_phone")
        if not (isinstance(email, str) and email.strip()) and not (isinstance(phone, str) and phone.strip()):
            raise ValueError("At least one of email or phone is required")
        return self


class WaitlistCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: UUID
    ticket_id: UUID | None = None
    name: str = Field(min_length=2, max_length=160)
    email: str = Field(min_length=3, max_length=320)
    phone: str | None = Field(default=None, max_length=32)

    @field_validator("name", "email", "phone", mode="before")
    @classmethod
    def trim_text(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("email")
    @classmethod
    def validate_waitlist_email(cls, value: str) -> str:
        if not re.fullmatch(r"[^\s@<>]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,63}", value):
            raise ValueError("Enter a valid email address")
        return value


def _contact_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _has_contact(responses: dict[str, Any], *, email: str | None = None, phone: str | None = None) -> bool:
    return bool(
        _contact_value(email)
        or _contact_value(phone)
        or _contact_value(responses.get("email"))
        or _contact_value(responses.get("phone"))
        or _contact_value(responses.get("guardian_email"))
        or _contact_value(responses.get("guardian_phone"))
    )


class EntryParticipantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    responses: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_name(self) -> "EntryParticipantIn":
        full_name = self.responses.get("full_name")
        if not isinstance(full_name, str) or not full_name.strip():
            raise ValueError("Full name is required")
        return self


class RiderRegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    responses: dict[str, Any] = Field(default_factory=dict)
    selections: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_contact(self) -> "RiderRegistrationIn":
        EntryParticipantIn(responses=self.responses)
        if not _has_contact(self.responses):
            raise ValueError("At least one of email or phone is required")
        return self


class EntryRegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: UUID
    participants: list[EntryParticipantIn] = Field(min_length=1, max_length=5)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    selections: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_contact(self) -> "EntryRegistrationIn":
        if not _has_contact(self.participants[0].responses, email=self.email, phone=self.phone):
            raise ValueError("At least one of email or phone is required for the entry")
        return self


class MarketingAttributionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    utm_source: str | None = Field(default=None, max_length=160)
    utm_medium: str | None = Field(default=None, max_length=160)
    utm_campaign: str | None = Field(default=None, max_length=160)
    utm_term: str | None = Field(default=None, max_length=160)
    utm_content: str | None = Field(default=None, max_length=160)
    captured_at: dt.datetime | None = None

    @field_validator("utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", mode="before")
    @classmethod
    def normalize_value(cls, value: Any) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None


class BatchRegistrationCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    waitlist_token: str | None = Field(default=None, min_length=40, max_length=200)
    # Limit tickets per transaction; doubles participants share one ticket.
    entries: list[EntryRegistrationIn] | None = Field(default=None, min_length=1, max_length=15)
    riders: list[RiderRegistrationIn] | None = Field(default=None, min_length=1, max_length=15)
    attribution: MarketingAttributionIn | None = None

    @model_validator(mode="after")
    def require_one_payload(self) -> "BatchRegistrationCreateIn":
        if bool(self.entries) == bool(self.riders):
            raise ValueError("Provide either entries or riders")
        counts = Counter(entry.ticket_id for entry in (self.entries or self.riders or []))
        if any(count > 10 for count in counts.values()):
            raise ValueError("At most 10 entries per ticket type are allowed")
        return self

    @property
    def effective_entries(self) -> list[EntryRegistrationIn]:
        if self.entries is not None:
            return self.entries
        return [
            EntryRegistrationIn(
                ticket_id=rider.ticket_id,
                email=rider.responses.get("email"),
                phone=rider.responses.get("phone"),
                participants=[EntryParticipantIn(responses=rider.responses)],
                selections=rider.selections,
            )
            for rider in (self.riders or [])
        ]


class ManualRegistrationCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: UUID
    ticket_id: UUID
    responses: dict[str, Any] = Field(default_factory=dict)
    selections: dict[str, Any] = Field(default_factory=dict)
    participants: list[EntryParticipantIn] | None = Field(default=None, min_length=1, max_length=5)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=32)
    payment_received: bool = False
    received_amount_paise: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def validate_payment(self) -> "ManualRegistrationCreateIn":
        if not self.payment_received and self.received_amount_paise is not None:
            raise ValueError("Received payment amount requires payment to be marked received")
        contact_responses = self.participants[0].responses if self.participants else self.responses
        if not _has_contact(contact_responses, email=self.email, phone=self.phone):
            raise ValueError("At least one of email or phone is required for the entry")
        return self


class PaymentReferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_token: str = Field(min_length=20, max_length=200)
    utr_reference: str | None = Field(default=None, max_length=120)

    @field_validator("confirmation_token")
    @classmethod
    def normalize_confirmation_token(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Confirmation token is required")
        return normalized

    @field_validator("utr_reference", mode="before")
    @classmethod
    def validate_utr_reference(cls, value: str | None) -> str | None:
        return normalize_payment_reference(value)


class ConfirmationLookupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirmation_token: str = Field(min_length=20, max_length=200)

    @field_validator("confirmation_token")
    @classmethod
    def normalize_confirmation_token(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Confirmation token is required")
        return normalized


class PaymentDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=1000)

    @field_validator("reason")
    @classmethod
    def normalize_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            return None
        if any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            raise ValueError("Decision reason contains unsupported characters")
        return normalized


class ClaimRegistrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    registration_reference: str = Field(min_length=4, max_length=40)
    claim_code: str = Field(min_length=6, max_length=32)

    @field_validator("registration_reference")
    @classmethod
    def normalize_registration_reference(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized:
            raise ValueError("Registration reference is required")
        return normalized

    @field_validator("claim_code")
    @classmethod
    def normalize_claim_code(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not normalized or not normalized.isalnum():
            raise ValueError("Claim code is invalid")
        return normalized


class CategoryTransferIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_ticket_id: UUID
    reason: str | None = Field(default=None, max_length=500)
