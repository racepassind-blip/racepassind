from __future__ import annotations

from app.sports import get_adapter

import datetime as dt
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.payment_service import normalize_upi_id
from app.services.registration_config_service import normalize_addon_config, normalize_field_config, normalize_team_field_config, is_team_field_config, normalize_waiver_config, normalize_pickup_points_config


class TicketCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    price_rupees: Decimal = Field(ge=Decimal("0"), max_digits=10, decimal_places=2)
    quantity: int = Field(gt=0, le=1000000)
    sale_start: dt.datetime | None = None
    sale_end: dt.datetime | None = None
    max_per_user: int = Field(default=1, ge=1, le=10)


class RaceCategoryCreateIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    distance: str | None = Field(default=None, max_length=80)
    description: str = Field(default="", max_length=1000)
    age_min: int | None = Field(default=None, ge=0, le=120)
    age_max: int | None = Field(default=None, ge=0, le=120)
    gender: str | None = Field(default=None, max_length=40)
    entry_type: Literal["singles", "doubles", "team"] = "singles"
    participants_per_entry: int = Field(default=1, ge=1, le=50)
    # Team-only: flexible size range (min 2, max 50)
    team_size_min: int | None = Field(default=None, ge=2, le=50)
    team_size_max: int | None = Field(default=None, ge=2, le=50)
    tickets: list[TicketCreateIn] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_entry_format(self):
        if self.entry_type == "singles":
            self.participants_per_entry = 1
            self.team_size_min = None
            self.team_size_max = None
        elif self.entry_type == "doubles":
            self.participants_per_entry = 2
            self.team_size_min = None
            self.team_size_max = None
        else:  # team
            if self.team_size_min is None or self.team_size_max is None:
                raise ValueError("Team categories require team_size_min and team_size_max")
            if self.team_size_min > self.team_size_max:
                raise ValueError("team_size_min must be less than or equal to team_size_max")
            # Keep participants_per_entry in sync (= min) for legacy compatibility
            self.participants_per_entry = self.team_size_min
        return self


class EventScheduleItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: dt.date | None = None
    time: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=240)


class TournamentFormatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tournament_format: Literal["league", "knockout"]


class OperationalFeaturesIn(BaseModel):
    """Organizer-controlled event-day tools. Both features are opt-in."""

    model_config = ConfigDict(extra="forbid")

    bib_numbers_enabled: bool = False
    results_enabled: bool = False


class OrganizerEventCreateV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    organization_id: UUID
    name: str = Field(min_length=2, max_length=200)
    description: str = Field(min_length=1, max_length=10000)
    sport: str = Field(min_length=2, max_length=40)
    event_date: dt.date
    event_end_date: dt.date | None = None
    registration_open: dt.datetime | None = None
    registration_close: dt.datetime | None = None
    location_name: str = Field(min_length=2, max_length=240)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    country: str = Field(default="India", min_length=2, max_length=120)
    banner_url: str | None = Field(default=None, max_length=2000)
    whatsapp_group_url: str | None = Field(default=None, max_length=2000)
    max_participants: int = Field(gt=0, le=1000000)
    waitlist_enabled: bool = False
    waitlist_offer_window: Literal["30", "60", "until_close"] = "30"
    approval_required: bool = False
    # Child eligibility is an explicit event setting; never infer it from the
    # event name or category label.
    allow_under_18: bool = False
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    rules: list[str] = Field(default_factory=list, max_length=50)
    schedule: list[EventScheduleItem] = Field(default_factory=list, max_length=50)
    field_config: dict[str, Any] = Field(default_factory=lambda: normalize_field_config(None))
    addon_config: dict[str, Any] = Field(default_factory=lambda: normalize_addon_config(None))
    sport_config: dict[str, Any] = Field(default_factory=dict)
    # Generic event-level waiver/declaration. Optional; disabled when omitted.
    waiver: dict[str, Any] = Field(default_factory=dict)
    # Generic event-level pickup points. Optional; disabled when omitted.
    pickup_points: dict[str, Any] = Field(default_factory=dict)
    payment_collection_method: Literal["DIRECT_UPI", "CASHFREE_MANAGED"] = Field(default="DIRECT_UPI")
    platform_fee_bearer: Literal["ORGANIZER", "PARTICIPANT"] = Field(default="ORGANIZER")
    # Refund policy (all optional — refund_policy_enabled defaults to false)
    refund_policy_enabled: bool = False
    refund_policy_type: Literal["full_refund", "partial_refund", "organizer_approval", "no_refund"] | None = None
    refund_cutoff_at: dt.datetime | None = None
    refund_percentage: int | None = Field(default=None, ge=1, le=100)
    platform_fee_refundable: bool = False
    refund_policy_text: str | None = Field(default=None, max_length=2000)
    categories: list[RaceCategoryCreateIn] = Field(min_length=1, max_length=20)

    @field_validator("field_config")
    @classmethod
    def validate_field_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        if is_team_field_config(value):
            return normalize_team_field_config(value)
        return normalize_field_config(value)

    @field_validator("addon_config")
    @classmethod
    def validate_addon_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        return normalize_addon_config(value)

    @model_validator(mode="after")
    def validate_category_distances(self):
        adapter = get_adapter(self.sport)
        self.sport_config = adapter.normalize_event_config(self.sport_config)
        for category in self.categories:
            category.distance = adapter.category_distance(category.distance)
        return self

    @model_validator(mode="after")
    def validate_approval_mode(self):
        if self.approval_required:
            has_paid_ticket = any(
                ticket.price_rupees > 0
                for category in self.categories
                for ticket in category.tickets
            )
            has_paid_addon = any(
                int(addon.get("price_paise", 0)) > 0
                for addon in self.addon_config.get("addons", [])
            )
            if has_paid_ticket or has_paid_addon or self.platform_fee_bearer == "PARTICIPANT":
                raise ValueError("Organizer approval is currently available only for fully free events")
        return self

    @model_validator(mode="after")
    def validate_waiver(self):
        normalized = normalize_waiver_config(self.waiver)
        # Capability gate: a sport that does not support waivers cannot enable one.
        if normalized.get("enabled") and not get_adapter(self.sport).supports_waiver:
            raise ValueError("This event type does not support a waiver")
        self.waiver = normalized
        return self

    @model_validator(mode="after")
    def validate_pickup_points(self):
        normalized = normalize_pickup_points_config(self.pickup_points)
        # Capability gate: a sport that does not support pickup points cannot enable them.
        if normalized.get("enabled") and not get_adapter(self.sport).supports_pickup_points:
            raise ValueError("This event type does not support pickup points")
        self.pickup_points = normalized
        return self

    @model_validator(mode="after")
    def validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must be provided together")
        return self

    @model_validator(mode="after")
    def validate_event_dates_and_schedule(self):
        end_date = self.event_end_date or self.event_date
        if end_date < self.event_date:
            raise ValueError("event_end_date must be on or after event_date")
        for item in self.schedule:
            if item.date is not None and not self.event_date <= item.date <= end_date:
                raise ValueError("Schedule item dates must fall within the event date range")
        return self


class OrganizerTicketUpdateIn(BaseModel):
    id: UUID | None = None
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=1000)
    price_rupees: Decimal = Field(ge=Decimal("0"), max_digits=10, decimal_places=2)
    quantity: int = Field(gt=0, le=1000000)
    sale_start: dt.datetime | None = None
    sale_end: dt.datetime | None = None
    max_per_user: int = Field(default=1, ge=1, le=10)


class OrganizerCategoryUpdateIn(BaseModel):
    id: UUID | None = None
    name: str = Field(min_length=2, max_length=120)
    distance: str | None = Field(default=None, max_length=80)
    description: str = Field(default="", max_length=1000)
    age_min: int | None = Field(default=None, ge=0, le=120)
    age_max: int | None = Field(default=None, ge=0, le=120)
    gender: str | None = Field(default=None, max_length=40)
    entry_type: Literal["singles", "doubles", "team"] = "singles"
    participants_per_entry: int = Field(default=1, ge=1, le=50)
    # Team-only: flexible size range (min 2, max 50)
    team_size_min: int | None = Field(default=None, ge=2, le=50)
    team_size_max: int | None = Field(default=None, ge=2, le=50)
    tickets: list[OrganizerTicketUpdateIn] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_entry_format(self):
        if self.entry_type == "singles":
            self.participants_per_entry = 1
            self.team_size_min = None
            self.team_size_max = None
        elif self.entry_type == "doubles":
            self.participants_per_entry = 2
            self.team_size_min = None
            self.team_size_max = None
        else:  # team
            if self.team_size_min is None or self.team_size_max is None:
                raise ValueError("Team categories require team_size_min and team_size_max")
            if self.team_size_min > self.team_size_max:
                raise ValueError("team_size_min must be less than or equal to team_size_max")
            # Keep participants_per_entry in sync (= min) for legacy compatibility
            self.participants_per_entry = self.team_size_min
        return self


class OrganizerEventUpdateV1(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=2, max_length=200)
    description: str = Field(min_length=1, max_length=10000)
    sport: str = Field(min_length=2, max_length=40)
    event_date: dt.date
    event_end_date: dt.date | None = None
    location_name: str = Field(min_length=2, max_length=240)
    address: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=120)
    state: str | None = Field(default=None, max_length=120)
    country: str = Field(default="India", min_length=2, max_length=120)
    banner_url: str | None = Field(default=None, max_length=2000)
    whatsapp_group_url: str | None = Field(default=None, max_length=2000)
    max_participants: int = Field(gt=0, le=1000000)
    waitlist_enabled: bool | None = None
    waitlist_offer_window: Literal["30", "60", "until_close"] | None = None
    approval_required: bool | None = None
    allow_under_18: bool | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    rules: list[str] = Field(default_factory=list, max_length=50)
    schedule: list[EventScheduleItem] = Field(default_factory=list, max_length=50)
    registration_open: dt.datetime | None = None
    registration_close: dt.datetime | None = None
    field_config: dict[str, Any] = Field(default_factory=lambda: normalize_field_config(None))
    addon_config: dict[str, Any] = Field(default_factory=lambda: normalize_addon_config(None))
    sport_config: dict[str, Any] = Field(default_factory=dict)
    # Generic event-level waiver/declaration. Omitting it preserves the stored value.
    waiver: dict[str, Any] = Field(default_factory=dict)
    # Generic event-level pickup points. Omitting it preserves the stored value.
    pickup_points: dict[str, Any] = Field(default_factory=dict)
    payment_collection_method: Literal["DIRECT_UPI", "CASHFREE_MANAGED"] | None = None
    platform_fee_bearer: Literal["ORGANIZER", "PARTICIPANT"] | None = None
    # Refund policy (all optional)
    refund_policy_enabled: bool | None = None
    refund_policy_type: Literal["full_refund", "partial_refund", "organizer_approval", "no_refund"] | None = None
    refund_cutoff_at: dt.datetime | None = None
    refund_percentage: int | None = Field(default=None, ge=1, le=100)
    platform_fee_refundable: bool | None = None
    refund_policy_text: str | None = Field(default=None, max_length=2000)
    categories: list[OrganizerCategoryUpdateIn] = Field(min_length=1, max_length=20)

    @field_validator("field_config")
    @classmethod
    def validate_field_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        if is_team_field_config(value):
            return normalize_team_field_config(value)
        return normalize_field_config(value)

    @field_validator("addon_config")
    @classmethod
    def validate_addon_config(cls, value: dict[str, Any]) -> dict[str, Any]:
        return normalize_addon_config(value)

    @model_validator(mode="after")
    def validate_category_distances(self):
        adapter = get_adapter(self.sport)
        if "sport_config" in self.model_fields_set:
            self.sport_config = adapter.normalize_event_config(self.sport_config)
        for category in self.categories:
            category.distance = adapter.category_distance(category.distance)
        return self

    @model_validator(mode="after")
    def validate_approval_mode(self):
        if self.approval_required:
            has_paid_ticket = any(
                ticket.price_rupees > 0
                for category in self.categories
                for ticket in category.tickets
            )
            has_paid_addon = any(
                int(addon.get("price_paise", 0)) > 0
                for addon in self.addon_config.get("addons", [])
            )
            if has_paid_ticket or has_paid_addon or self.platform_fee_bearer == "PARTICIPANT":
                raise ValueError("Organizer approval is currently available only for fully free events")
        return self

    @model_validator(mode="after")
    def validate_waiver(self):
        if "waiver" in self.model_fields_set:
            normalized = normalize_waiver_config(self.waiver)
            if normalized.get("enabled") and not get_adapter(self.sport).supports_waiver:
                raise ValueError("This event type does not support a waiver")
            self.waiver = normalized
        return self

    @model_validator(mode="after")
    def validate_pickup_points(self):
        if "pickup_points" in self.model_fields_set:
            normalized = normalize_pickup_points_config(self.pickup_points)
            if normalized.get("enabled") and not get_adapter(self.sport).supports_pickup_points:
                raise ValueError("This event type does not support pickup points")
            self.pickup_points = normalized
        return self

    @model_validator(mode="after")
    def validate_event_dates_and_schedule(self):
        end_date = self.event_end_date or self.event_date
        if end_date < self.event_date:
            raise ValueError("event_end_date must be on or after event_date")
        for item in self.schedule:
            if item.date is not None and not self.event_date <= item.date <= end_date:
                raise ValueError("Schedule item dates must fall within the event date range")
        return self

    @model_validator(mode="after")
    def validate_coordinates(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Latitude and longitude must be provided together")
        return self


class RegistrationStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["open", "closed"]


class PaymentSettingsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upi_id: str = Field(min_length=5, max_length=255)
    payee_name: str = Field(min_length=2, max_length=120)
    instructions: str = Field(min_length=2, max_length=2000)

    @field_validator("upi_id")
    @classmethod
    def validate_upi_id(cls, value: str) -> str:
        return normalize_upi_id(value)

    @field_validator("payee_name", "instructions")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or any(ord(character) < 32 or ord(character) == 127 for character in normalized):
            raise ValueError("Payment text contains unsupported characters")
        return normalized


def rupees_to_paise(value: Decimal) -> int:
    paise = value * 100
    result = int(paise)
    if Decimal(result) != paise:
        raise ValueError("Price must have no more than two decimal places")
    return result
