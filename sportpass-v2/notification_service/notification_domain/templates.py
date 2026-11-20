"""Allowlisted, escaped notification templates."""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Mapping
from urllib.parse import urlparse

from .errors import NotificationCommandError


@dataclass(frozen=True, slots=True)
class RenderedEmail:
    subject: str
    text_body: str
    html_body: str


@dataclass(frozen=True, slots=True)
class RenderedWhatsApp:
    template_name: str
    language_code: str
    parameters: tuple[str, ...]


_REQUIRED_VARIABLES: dict[str, tuple[str, ...]] = {
    "registration.confirmed": ("event_name", "participant_name", "order_id", "ticket_url"),
    "payment.receipt": ("event_name", "participant_name", "order_id", "amount_display", "ticket_url"),
    "registration.cancelled": ("event_name", "participant_name", "order_id", "refund_status", "refund_amount_display"),
    "refund.confirmed": ("event_name", "participant_name", "order_id", "refund_amount_display"),
    "refund.failed": ("event_name", "participant_name", "order_id", "refund_status"),
}


def render_email(template_id: str, template_version: int, locale: str, variables: Mapping[str, str]) -> RenderedEmail:
    _validate_template(template_id, template_version, locale, variables)
    value = {key: escape(item) for key, item in variables.items()}
    if template_id == "registration.confirmed":
        subject = f"Registration confirmed — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\nYour registration for {variables['event_name']} is confirmed. "
            f"Order: {variables['order_id']}.\nTicket: {variables['ticket_url']}\n"
        )
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your registration for <strong>{value['event_name']}</strong> is confirmed.", value["order_id"], value["ticket_url"])
    elif template_id == "payment.receipt":
        subject = f"Payment receipt — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\nPayment received for {variables['event_name']}. "
            f"Amount: {variables['amount_display']}. Order: {variables['order_id']}.\nTicket: {variables['ticket_url']}\n"
        )
        html = _layout(subject, f"Hi {value['participant_name']},", f"Payment of <strong>{value['amount_display']}</strong> was received for <strong>{value['event_name']}</strong>.", value["order_id"], value["ticket_url"])
    elif template_id == "registration.cancelled":
        subject = f"Registration cancelled — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\nYour registration for {variables['event_name']} was cancelled. "
            f"Refund status: {variables['refund_status']}. Amount: {variables['refund_amount_display']}.\n"
        )
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your registration for <strong>{value['event_name']}</strong> was cancelled. Refund status: <strong>{value['refund_status']}</strong>.", value["order_id"], None)
    elif template_id == "refund.confirmed":
        subject = f"Refund confirmed — {value['event_name']}"
        text = f"Hi {variables['participant_name']},\n\nYour refund of {variables['refund_amount_display']} for {variables['event_name']} is confirmed. Order: {variables['order_id']}.\n"
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your refund of <strong>{value['refund_amount_display']}</strong> for <strong>{value['event_name']}</strong> is confirmed.", value["order_id"], None)
    else:
        subject = f"Refund update — {value['event_name']}"
        text = f"Hi {variables['participant_name']},\n\nYour refund for {variables['event_name']} needs review. Status: {variables['refund_status']}. Order: {variables['order_id']}.\n"
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your refund for <strong>{value['event_name']}</strong> needs review. Status: <strong>{value['refund_status']}</strong>.", value["order_id"], None)
    return RenderedEmail(subject, text, html)


def render_whatsapp(template_id: str, template_version: int, locale: str, variables: Mapping[str, str]) -> RenderedWhatsApp:
    _validate_template(template_id, template_version, locale, variables)
    ordered = _REQUIRED_VARIABLES[template_id]
    return RenderedWhatsApp(
        template_name=f"sportpass_{template_id.replace('.', '_')}",
        language_code="en_US" if locale == "en-in" else "hi",
        parameters=tuple(variables[name] for name in ordered),
    )


def _validate_template(template_id: str, template_version: int, locale: str, variables: Mapping[str, str]) -> None:
    if template_version != 1 or locale not in {"en-in", "hi-in"} or template_id not in _REQUIRED_VARIABLES:
        raise NotificationCommandError("notification template is unsupported")
    missing = [name for name in _REQUIRED_VARIABLES[template_id] if name not in variables]
    if missing:
        raise NotificationCommandError("notification template variables are incomplete")
    ticket_url = variables.get("ticket_url")
    if ticket_url is not None:
        parsed = urlparse(ticket_url)
        if parsed.scheme != "https" or parsed.netloc != "sportpassindia.com" or not parsed.path.startswith("/"):
            raise NotificationCommandError("ticket_url is not an approved HTTPS URL")


def _layout(subject: str, greeting: str, message: str, order_id: str, ticket_url: str | None) -> str:
    ticket = f'<p><a href="{ticket_url}">View your ticket</a></p>' if ticket_url else ""
    return f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>{greeting}</p><p>{message}</p><p>Order: <code>{escape(order_id)}</code></p>{ticket}<p>SportPass India</p></body></html>"
