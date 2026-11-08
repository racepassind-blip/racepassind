from __future__ import annotations

import datetime as dt
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TicketTierOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    price: int
    description: str
    available: int
    entryType: Literal["singles", "doubles", "team"] = "singles"
    participantsPerEntry: int = 1
    teamSizeMin: int | None = None
    teamSizeMax: int | None = None
    # Public eligibility guidance for age-constrained categories.
    categoryId: UUID | None = None
    categoryName: str | None = None
    ageMin: int | None = None
    ageMax: int | None = None


class OrganizerInfoOut(BaseModel):
    name: str
    logoUrl: str | None = None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    date: str
    endDate: str | None = None
    location: str
    locationDetails: dict[str, str | float | None]
    category: str
    image: str
    description: str
    distance: str
    participants: int
    maxParticipants: int
    waitlistEnabled: bool = False
    waitlistOfferWindow: str = "30"
    waitlistOpen: bool = False
    approvalRequired: bool = False
    organizer: str
    organizerInfo: OrganizerInfoOut
    rules: list[str]
    schedule: list[dict[str, str]]
    fieldConfig: dict
    addonConfig: dict
    waiver: dict = {}
    pickupPoints: dict = {}
    operationalFeatures: dict = {}
    registrationOpen: str | None = None
    registrationClose: str | None = None
    registrationStatus: Literal["open", "closed"] = "open"
    eventEnded: bool = False
    tiers: list[TicketTierOut]
    # SportPass platform-fee context so the participant total can be previewed.
    platformFeeBearer: Literal["ORGANIZER", "PARTICIPANT"] = "ORGANIZER"
    paymentCollectionMethod: Literal["DIRECT_UPI", "CASHFREE_MANAGED"] = "DIRECT_UPI"
    sportPassFeePercentageBasisPoints: int = 400
    sportPassFeeMinimumPaise: int = 2000
    sportPassFeeMaximumPaise: int = 6000
    sportPassFeeFixedPaise: int = 0
    # Refund policy (shown to participants only when enabled)
    refundPolicyEnabled: bool = False
    refundPolicyType: Literal["full_refund", "partial_refund", "organizer_approval", "no_refund"] | None = None
    refundCutoffAt: str | None = None
    refundPercentage: int | None = None
    platformFeeRefundable: bool | None = False
    refundPolicyText: str | None = None


class OrganizerTicketIn(BaseModel):
    name: str
    price: int
    quantity: int
    saleStart: dt.datetime | None = None
    saleEnd: dt.datetime | None = None


class OrganizerEventCreateIn(BaseModel):
    name: str
    description: str = ""
    category: str
    location: str
    eventDate: dt.date
    bannerUrl: str | None = None
    distance: str = "TBD"
    maxParticipants: int = 1000
    rules: list[str] = []
    tickets: list[OrganizerTicketIn]
