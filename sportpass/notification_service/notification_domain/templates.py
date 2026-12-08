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
    attachments: tuple["EmailAttachment", ...] = ()


@dataclass(frozen=True, slots=True)
class EmailAttachment:
    filename: str
    content_type: str
    content: bytes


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
    "refund.reviewed": ("event_name", "participant_name", "order_id", "refund_status", "refund_amount_display", "reviewer_note"),
    "organizer.refund.confirmed": ("event_name", "organizer_name", "participant_name", "order_id", "refund_amount_display"),
    "organizer.refund.failed": ("event_name", "organizer_name", "participant_name", "order_id", "refund_status", "refund_amount_display"),
    "organizer.application.approved": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "organizer.application.rejected": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "organizer.application.changes_requested": ("applicant_name", "organization_name", "application_id", "reason", "status_url"),
    "organizer.paid_verification.verified": ("applicant_name", "organization_name", "details", "setup_url"),
    "organizer.paid_verification.rejected": ("applicant_name", "organization_name", "details", "setup_url"),
    "admin.provider_test": ("provider_name", "admin_name"),
}


def render_email(template_id: str, template_version: int, locale: str, variables: Mapping[str, str]) -> RenderedEmail:
    _validate_template(template_id, template_version, locale, variables)
    value = {key: escape(item) for key, item in variables.items()}
    if template_id == "registration.confirmed":
        subject = f"Registration confirmed — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\n"
            f"Your registration for {variables['event_name']} is confirmed.\n\n"
            f"Your SportPass PDF ticket is attached to this email. Keep it handy for event day.\n"
            f"Registration: {variables.get('registration_reference') or variables['order_id']}\n"
            f"Open your ticket online: {variables['ticket_url']}\n\n"
            "See you at the event,\nSportPass India\n"
        )
        html = _layout(
            subject,
            f"Hi {value['participant_name']},",
            f"Your registration for <strong>{value['event_name']}</strong> is confirmed.",
            value.get("registration_reference") or value["order_id"],
            value["ticket_url"],
            attachment_note=True,
        )
    elif template_id == "payment.receipt":
        subject = f"Payment receipt — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\n"
            f"Your payment of {variables['amount_display']} for {variables['event_name']} was received.\n\n"
            f"Your SportPass PDF ticket is attached to this email. Keep it handy for event day.\n"
            f"Registration: {variables.get('registration_reference') or variables['order_id']}\n"
            f"Open your ticket online: {variables['ticket_url']}\n\n"
            "See you at the event,\nSportPass India\n"
        )
        html = _layout(
            subject,
            f"Hi {value['participant_name']},",
            f"Payment of <strong>{value['amount_display']}</strong> was received for <strong>{value['event_name']}</strong>.",
            value.get("registration_reference") or value["order_id"],
            value["ticket_url"],
            attachment_note=True,
        )
    elif template_id == "registration.cancelled":
        subject = f"Registration cancelled — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\nYour registration for {variables['event_name']} was cancelled. "
            f"Refund status: {variables['refund_status']}. Amount: {variables['refund_amount_display']}.\n"
        )
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your registration for <strong>{value['event_name']}</strong> was cancelled. Refund status: <strong>{value['refund_status']}</strong>.", value.get("registration_reference") or value["order_id"], None)
    elif template_id == "refund.confirmed":
        subject = f"Refund confirmed — {value['event_name']}"
        text = f"Hi {variables['participant_name']},\n\nYour refund of {variables['refund_amount_display']} for {variables['event_name']} is confirmed. Registration: {variables.get('registration_reference') or variables['order_id']}.\n"
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your refund of <strong>{value['refund_amount_display']}</strong> for <strong>{value['event_name']}</strong> is confirmed.", value.get("registration_reference") or value["order_id"], None)
    elif template_id == "refund.reviewed":
        approved = variables["refund_status"] == "APPROVED"
        outcome = "approved" if approved else "declined"
        subject = f"Refund request {outcome} — {value['event_name']}"
        text = (
            f"Hi {variables['participant_name']},\n\n"
            f"Your refund request for {variables['event_name']} was {outcome}.\n"
            f"Refund amount: {variables['refund_amount_display']}\n"
            f"Registration: {variables.get('registration_reference') or variables['order_id']}\n"
            f"Organizer note: {variables['reviewer_note'] or 'No additional note.'}\n"
        )
        html = _layout(
            subject,
            f"Hi {value['participant_name']},",
            f"Your refund request for <strong>{value['event_name']}</strong> was <strong>{outcome}</strong>. "
            f"Amount: <strong>{value['refund_amount_display']}</strong>.<br><br>"
            f"Organizer note: {value['reviewer_note'] or 'No additional note.'}",
            value.get("registration_reference") or value["order_id"],
            None,
        )
    elif template_id == "organizer.refund.confirmed":
        subject = f"Refund completed — {value['event_name']}"
        text = (
            f"Hi {variables['organizer_name']},\n\n"
            f"The refund of {variables['refund_amount_display']} for {variables['participant_name']} "
            f"in {variables['event_name']} is confirmed. Registration: {variables.get('registration_reference') or variables['order_id']}.\n"
        )
        html = _layout(
            subject,
            f"Hi {value['organizer_name']},",
            f"The refund of <strong>{value['refund_amount_display']}</strong> for "
            f"<strong>{value['participant_name']}</strong> in <strong>{value['event_name']}</strong> is confirmed.",
            value.get("registration_reference") or value["order_id"],
            None,
        )
    elif template_id == "organizer.refund.failed":
        subject = f"Refund needs attention — {value['event_name']}"
        text = (
            f"Hi {variables['organizer_name']},\n\n"
            f"The refund of {variables['refund_amount_display']} for {variables['participant_name']} "
            f"in {variables['event_name']} is {variables['refund_status']}. "
            f"Registration: {variables.get('registration_reference') or variables['order_id']}. Please coordinate with SportPass support before sending another refund.\n"
        )
        html = _layout(
            subject,
            f"Hi {value['organizer_name']},",
            f"The refund of <strong>{value['refund_amount_display']}</strong> for "
            f"<strong>{value['participant_name']}</strong> in <strong>{value['event_name']}</strong> is "
            f"<strong>{value['refund_status']}</strong>. Please coordinate with SportPass support before sending another refund.",
            value.get("registration_reference") or value["order_id"],
            None,
        )
    elif template_id == "organizer.application.approved":
        subject = f"Organizer application approved — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour organizer application for {variables['organization_name']} has been approved. You can sign in and finish your organizer setup.\nCheck status: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"Your organizer application for <strong>{value['organization_name']}</strong> has been approved. You can sign in and finish your organizer setup.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "organizer.application.rejected":
        subject = f"Organizer application update — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour organizer application for {variables['organization_name']} was not approved.\nReason: {variables['reason']}\nCheck status: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"Your organizer application for <strong>{value['organization_name']}</strong> was not approved.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "organizer.application.changes_requested":
        subject = f"Corrections requested — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nSportPass needs corrections to your organizer application for {variables['organization_name']}.\nRequested corrections: {variables['reason']}\nUpdate your application: {variables['status_url']}\n"
        html = _application_layout(subject, f"Hi {value['applicant_name']},", f"SportPass needs corrections to your organizer application for <strong>{value['organization_name']}</strong>.", value["application_id"], value["status_url"], value["reason"])
    elif template_id == "organizer.paid_verification.verified":
        subject = f"Paid-event verification approved — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour paid-event verification for {variables['organization_name']} has been approved.\n{variables['details']}\nOpen payment access: {variables['setup_url']}\n"
        html = _verification_layout(subject, f"Hi {value['applicant_name']},", f"Your paid-event verification for <strong>{value['organization_name']}</strong> has been approved.", value["setup_url"], value["details"])
    elif template_id == "organizer.paid_verification.rejected":
        subject = f"Paid-event verification needs changes — {value['organization_name']}"
        text = f"Hi {variables['applicant_name']},\n\nYour paid-event verification for {variables['organization_name']} needs changes before paid registrations can be enabled.\nReason: {variables['details']}\nReview and resubmit: {variables['setup_url']}\n"
        html = _verification_layout(subject, f"Hi {value['applicant_name']},", f"Your paid-event verification for <strong>{value['organization_name']}</strong> needs changes before paid registrations can be enabled.", value["setup_url"], value["details"])
    elif template_id == "admin.provider_test":
        subject = f"SportPass {value['provider_name']} test email"
        text = f"Hello {variables['admin_name']},\n\nThis is a test email sent through the SportPass {variables['provider_name']} provider.\n"
        html = f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>Hello {value['admin_name']},</p><p>This is a test email sent through the SportPass <strong>{value['provider_name']}</strong> provider.</p><p>SportPass India</p></body></html>"
    else:
        subject = f"Refund update — {value['event_name']}"
        text = f"Hi {variables['participant_name']},\n\nYour refund for {variables['event_name']} needs review. Status: {variables['refund_status']}. Registration: {variables.get('registration_reference') or variables['order_id']}.\n"
        html = _layout(subject, f"Hi {value['participant_name']},", f"Your refund for <strong>{value['event_name']}</strong> needs review. Status: <strong>{value['refund_status']}</strong>.", value.get("registration_reference") or value["order_id"], None)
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
        parameters=tuple((variables.get("registration_reference") or variables[name]) if name == "order_id" else variables[name] for name in ordered),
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
        if parsed.scheme != "https" or not _is_sportpass_host(parsed.hostname) or not parsed.path.startswith("/"):
            raise NotificationCommandError("ticket_url is not an approved HTTPS URL")
    status_url = variables.get("status_url")
    if status_url is not None:
        parsed = urlparse(status_url)
        if parsed.scheme != "https" or not _is_sportpass_host(parsed.hostname) or parsed.path != "/signup":
            raise NotificationCommandError("status_url is not an approved HTTPS URL")
    setup_url = variables.get("setup_url")
    if setup_url is not None:
        parsed = urlparse(setup_url)
        if parsed.scheme != "https" or not _is_sportpass_host(parsed.hostname) or parsed.path != "/organizer":
            raise NotificationCommandError("setup_url is not an approved HTTPS URL")


def _is_sportpass_host(host: str | None) -> bool:
    return host == "sportpassindia.com" or (
        host is not None and host.endswith(".sportpassindia.com")
    )


def _layout(
    subject: str,
    greeting: str,
    message: str,
    registration_reference: str,
    ticket_url: str | None,
    *,
    attachment_note: bool = False,
) -> str:
    safe_subject = escape(subject)
    safe_ticket_url = escape(ticket_url, quote=True) if ticket_url else ""
    ticket = (
        f'<a href="{safe_ticket_url}" style="display:inline-block;padding:13px 20px;background:#f97316;color:#ffffff;text-decoration:none;border-radius:8px;font-weight:700;">Open your ticket</a>'
        if safe_ticket_url
        else ""
    )
    attachment = (
        '<p style="margin:18px 0 0;padding:12px 14px;background:#fff7ed;border:1px solid #fed7aa;border-radius:8px;color:#9a3412;font-size:14px;line-height:1.5;">Your PDF ticket is attached to this email. Please download it before event day.</p>'
        if attachment_note
        else ""
    )
    return (
        '<!doctype html><html><body style="margin:0;background:#f8fafc;font-family:Arial,Helvetica,sans-serif;color:#172033;">'
        '<div style="padding:28px 12px;"><table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:620px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:14px;overflow:hidden;">'
        '<tr><td style="padding:22px 28px;background:#172033;color:#ffffff;"><div style="font-size:13px;letter-spacing:2px;font-weight:700;color:#fdba74;">SPORTPASS INDIA</div><div style="margin-top:8px;font-size:22px;font-weight:700;">Your event pass, ready to go</div></td></tr>'
        '<tr><td style="padding:30px 28px;">'
        f'<h1 style="margin:0 0 18px;font-size:25px;line-height:1.25;color:#172033;">{safe_subject}</h1>'
        f'<p style="margin:0 0 12px;font-size:16px;line-height:1.6;">{greeting}</p>'
        f'<p style="margin:0;font-size:16px;line-height:1.6;">{message}</p>'
        '<div style="margin:22px 0;padding:16px 18px;background:#f8fafc;border:1px solid #e2e8f0;border-radius:10px;">'
        f'<div style="font-size:12px;text-transform:uppercase;letter-spacing:1px;color:#64748b;">Registration reference</div><div style="margin-top:6px;font-family:monospace;font-size:14px;color:#172033;word-break:break-all;">{escape(registration_reference)}</div></div>'
        f'{ticket}{attachment}'
            '<p style="margin:28px 0 0;color:#64748b;font-size:13px;line-height:1.6;">The secure ticket page creates a temporary download link and checks the latest registration status. If the button does not open, use the attached PDF ticket.</p>'
        '</td></tr><tr><td style="padding:18px 28px;border-top:1px solid #e2e8f0;color:#64748b;font-size:13px;">SportPass India · Making every finish line easier.</td></tr>'
        '</table></div></body></html>'
    )


def _application_layout(subject: str, greeting: str, message: str, application_id: str, status_url: str, reason: str) -> str:
    details = f"<p>Reason: {escape(reason)}</p>" if reason else ""
    return f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>{greeting}</p><p>{message}</p>{details}<p><a href=\"{escape(status_url)}\">Check your application</a></p><p>SportPass India</p></body></html>"


def _verification_layout(subject: str, greeting: str, message: str, setup_url: str, details: str) -> str:
    safe_url = escape(setup_url, quote=True)
    return (
        f"<!doctype html><html><body><h2>{escape(subject)}</h2><p>{greeting}</p><p>{message}</p>"
        f"<p>Details: {escape(details)}</p>"
        f"<p><a href=\"{safe_url}\">Open payment access</a></p><p>SportPass India</p></body></html>"
    )
