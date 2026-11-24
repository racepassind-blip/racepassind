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
    "organizer.application.approved": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "organizer.application.rejected": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "organizer.application.changes_requested": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "admin.provider_test": ("provider_name", "admin_name"),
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
    elif template_id == "organizer.application.approved":
        subject = f"Organizer application approved — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour organizer application for {variables['organization_name']} has been approved. You can sign in and finish your organizer setup.\nApplication: {variables['application_id']}\nCheck status: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"Your organizer application for <strong>{value['organization_name']}</strong> has been approved. You can sign in and finish your organizer setup.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "organizer.application.rejected":
        subject = f"Organizer application update — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour organizer application for {variables['organization_name']} was not approved.\nReason: {variables['reason']}\nApplication: {variables['application_id']}\nCheck status: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"Your organizer application for <strong>{value['organization_name']}</strong> was not approved.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "organizer.application.changes_requested":
        subject = f"Corrections requested — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nSportPass needs corrections to your organizer application for {variables['organization_name']}.\nRequested corrections: {variables['reason']}\nApplication: {variables['application_id']}\nUpdate your application: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"SportPass needs corrections to your organizer application for <strong>{value['organization_name']}</strong>.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "admin.provider_test":
        subject = f"SportPass {value['provider_name']} test email"
        text = f"Hello {variables['admin_name']},\n\nThis is a test email sent through the SportPass {variables['provider_name']} provider.\n"
        html = f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>Hello {value['admin_name']},</p><p>This is a test email sent through the SportPass <strong>{value['provider_name']}</strong> provider.</p><p>SportPass India</p></body></html>"
    else:
        subject = f"Refund update — {value['event_name']}"
        text = f"Hi {variables['participant_name']},\n\nYour refund for {variables['event_name']} needs review. Status: {variables['refund_status']}. Order: {variables['order_id']}.\n"
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your refund for <strong>{value['event_name']}</strong> needs review. Status: <strong>{value['refund_status']}</strong>.", value["order_id"], None)
    return RenderedEmail(subject, text, html)


def render_whatsapp(
    template_id: str,
    template_version: int,
    locale: str,
    variables: Mapping[str, str],
    *,
    template_name: str | None = None,
    language_code: str | None = None,
) -> RenderedWhatsApp:
    _validate_template(template_id, template_version, locale, variables)
    ordered = _REQUIRED_VARIABLES[template_id]
    return RenderedWhatsApp(
        template_name=template_name or f"sportpass_{template_id.replace('.', '_')}",
        language_code=language_code or ("en_US" if locale == "en-in" else "hi"),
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
    status_url = variables.get("status_url")
    if status_url is not None:
        parsed = urlparse(status_url)
        if parsed.scheme != "https" or parsed.netloc != "sportpassindia.com" or parsed.path != "/signup":
            raise NotificationCommandError("status_url is not an approved HTTPS URL")


def _layout(subject: str, greeting: str, message: str, order_id: str, ticket_url: str | None) -> str:
    ticket = f'<p><a href="{ticket_url}">View your ticket</a></p>' if ticket_url else ""
    return f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>{greeting}</p><p>{message}</p><p>Order: <code>{escape(order_id)}</code></p>{ticket}<p>SportPass India</p></body></html>"


def _application_layout(subject: str, greeting: str, message: str, application_id: str, status_url: str, reason: str) -> str:
    details = f"<p>Reason: {escape(reason)}</p>" if reason else ""
    return f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>{greeting}</p><p>{message}</p>{details}<p>Application: <code>{escape(application_id)}</code></p><p><a href=\"{escape(status_url)}\">Check your application</a></p><p>SportPass India</p></body></html>"
