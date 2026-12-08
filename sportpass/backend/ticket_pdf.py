"""Signed ticket credentials and the printable SportPass admission pass.

The ticket PDF is deliberately rendered in the worker rather than in the
browser. The QR value remains the opaque, signed credential used by check-in;
the rest of this module only controls the presentation of the frozen booking
snapshot that is passed to the worker.
"""

from __future__ import annotations

import base64
from datetime import datetime
from html import escape
from io import BytesIO
import hashlib
import hmac
import json
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph
import qrcode


_PAGE_WIDTH, _PAGE_HEIGHT = A4
_PAGE_MARGIN = 16 * mm
_CONTENT_WIDTH = _PAGE_WIDTH - (2 * _PAGE_MARGIN)
_NAVY = colors.HexColor("#102A43")
_TEAL = colors.HexColor("#0F7185")
_ORANGE = colors.HexColor("#F97316")
_TEXT = colors.HexColor("#1F3445")
_MUTED = colors.HexColor("#657786")
_BORDER = colors.HexColor("#D9E3EA")
_PALE_GRAY = colors.HexColor("#F7F9FB")
_PALE_NAVY = colors.HexColor("#EEF5F8")
_PALE_ORANGE = colors.HexColor("#FFF1E8")
_ORANGE_BORDER = colors.HexColor("#FDBA8C")
_WHITE = colors.white
_IST = ZoneInfo("Asia/Kolkata")


def signed_ticket_token(*, ticket_id: str, registration_id: str, version: int, secret: str) -> str:
    if len(secret) < 32:
        raise ValueError("ticket signing secret must be at least 32 characters")
    payload = {"v": 1, "ticketId": ticket_id, "registrationId": registration_id, "version": version}
    encoded = _base64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded}.{_base64url(signature)}"


def verify_ticket_token(token: str, *, secret: str) -> dict[str, Any] | None:
    if len(secret) < 32:
        return None
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(secret.encode("utf-8"), encoded.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(signature, _base64url(expected)):
            return None
        payload = json.loads(_base64url_decode(encoded))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) and payload.get("v") == 1 else None


def render_ticket_pdf(
    *,
    event_name: str,
    event_start: str,
    ticket_name: str,
    participant_name: str,
    order_id: str,
    ticket_id: str,
    qr_token: str,
    event_end: str | None = None,
    event_location: str | None = None,
    event_address: str | None = None,
    event_description: str | None = None,
    organizer_name: str | None = None,
    organizer_website: str | None = None,
    organizer_city: str | None = None,
    organizer_state: str | None = None,
    registration_reference: str | None = None,
    category_name: str | None = None,
    participant_email: str | None = None,
    participant_phone: str | None = None,
    participant_names: Iterable[str] | None = None,
    participant_total_paise: int | None = None,
    currency: str = "INR",
    payment_status: str | None = None,
    registration_status: str = "confirmed",
    quantity: int = 1,
    extras: Iterable[tuple[str, str]] | None = None,
    event_rules: Iterable[str] | None = None,
) -> bytes:
    """Render the V1-compatible single-page ticket layout.

    The original V2 renderer was a plain text page. This layout keeps the same
    signed QR and identifiers while matching the V1 presentation shell:
    branded header, organizer mark, event/QR card, confirmation strip, attendee
    details, selected extras, and event-day instructions.
    """

    if not qr_token:
        raise ValueError("ticket QR credential is required")

    reference = registration_reference or order_id
    organizer = _single_line(organizer_name or "Event organizer")
    names = [name for name in (participant_names or [participant_name]) if str(name).strip()]
    if not names:
        names = [participant_name or "Participant"]
    rules = [str(rule).strip() for rule in (event_rules or []) if str(rule).strip()]
    selected_extras = [
        (str(label).strip(), str(value).strip())
        for label, value in (extras or [])
        if str(label).strip() and str(value).strip()
    ]

    output = BytesIO()
    document = canvas.Canvas(output, pagesize=A4)
    document.setTitle(f"{_single_line(event_name)} - participant ticket")
    document.setAuthor("SportPass India")
    document.setSubject("Confirmed event registration")

    # The content is intentionally compact so the normal ticket is one
    # printable page, matching the V1 download/email experience.
    left = _PAGE_MARGIN
    y = _PAGE_HEIGHT - 13 * mm

    y = _draw_header(document, left, y, registration_status)
    y -= 3 * mm
    y = _draw_organizer(document, left, y, organizer, organizer_website)
    y -= 3 * mm
    y = _draw_event_card(
        document,
        left,
        y,
        event_name=event_name,
        event_start=event_start,
        event_end=event_end,
        event_location=event_location,
        event_address=event_address,
        qr_token=qr_token,
    )
    y -= 3 * mm
    y = _draw_status_strip(document, left, y, reference, len(names) > 1)
    y -= 3 * mm

    _draw_section_label(document, left, y, "YOUR ENTRY")
    y -= 5 * mm
    detail_rows: list[tuple[str, str, str, str]] = [
        ("Participant", names[0], "Ticket", ticket_name),
        ("Category", category_name or "General admission", "Participants", str(max(quantity, len(names)))),
        ("Registration total", _money(participant_total_paise, currency), "Payment status", _payment_status(payment_status)),
    ]
    y = _draw_detail_table(document, left, y, detail_rows)

    contact = " - ".join(value for value in (participant_email, participant_phone) if value)
    if contact or len(names) > 1:
        y -= 2 * mm
        extra_detail_rows: list[tuple[str, str]] = []
        if contact:
            extra_detail_rows.append(("Registration contact", contact))
        if len(names) > 1:
            extra_detail_rows.append(("Registered participants", " - ".join(names)))
        y = _draw_full_width_details(document, left, y, extra_detail_rows)

    if selected_extras:
        y -= 3 * mm
        _draw_section_label(document, left, y, "YOUR EXTRAS")
        y -= 4.5 * mm
        y = _draw_extras(document, left, y, selected_extras)

    y -= 3 * mm
    support_height = _support_card_height(rules)
    if y - support_height < 18 * mm:
        # Keep the footer clear even for unusually long organizer instructions.
        rules = rules[:2]
        support_height = _support_card_height(rules)
    _draw_support_card(
        document,
        left,
        y,
        height=support_height,
        organizer=organizer,
        organizer_website=organizer_website,
        organizer_city=organizer_city,
        organizer_state=organizer_state,
        rules=rules,
    )
    lower_y = y - support_height - 5 * mm
    lower_y = _draw_lower_section(
        document,
        left,
        lower_y,
        "TICKET VALIDITY",
        "This pass is issued for the event, date and attendee shown above. Entry is subject to the live registration status verified by the check-in team. Keep the QR code ready at the venue.",
    )
    if event_description:
        description = _single_line(event_description, 240)
        if len(_single_line(event_description, 1000)) > 240:
            description += "..."
        about_top = lower_y - 4 * mm
        # The short event summary is helpful, but never let it crowd the
        # footer when a group ticket already uses most of the page.
        if about_top - 45 > 18 * mm:
            _draw_lower_section(document, left, about_top, "ABOUT THIS EVENT", description)
    _draw_footer(document, left, reference)
    document.showPage()
    document.save()
    return output.getvalue()


def render_ticket_qr_png(qr_token: str) -> bytes:
    """Render the opaque signed ticket credential as a private PNG asset."""

    code = qrcode.make(qr_token)
    output = BytesIO()
    code.save(output, format="PNG")
    return output.getvalue()


def _draw_header(document: canvas.Canvas, left: float, top: float, status: str) -> float:
    height = 20 * mm
    bottom = top - height
    document.setFillColor(_NAVY)
    document.roundRect(left, bottom, _CONTENT_WIDTH, height, 3, fill=1, stroke=0)
    document.setFillColor(_ORANGE)
    document.rect(left, bottom, 4 * mm, height, fill=1, stroke=0)
    document.setFillColor(colors.HexColor("#BFE5EA"))
    document.setFont("Helvetica-Bold", 7)
    document.drawString(left + 13 * mm, top - 14, "SPORTPASS INDIA")
    document.setFillColor(colors.HexColor("#FBFCFD"))
    document.setFont("Helvetica-Bold", 15)
    document.drawString(left + 13 * mm, top - 31, "EVENT ENTRY PASS")

    badge_width = 45 * mm
    document.setFillColor(_ORANGE)
    document.rect(left + _CONTENT_WIDTH - badge_width, bottom, badge_width, height, fill=1, stroke=0)
    document.setFillColor(_NAVY)
    document.setFont("Helvetica-Bold", 8)
    document.drawCentredString(left + _CONTENT_WIDTH - badge_width / 2, top - 18, _status_label(status))
    document.setFont("Helvetica-Bold", 7.5)
    document.drawCentredString(left + _CONTENT_WIDTH - badge_width / 2, top - 33, "ONE ENTRY - LIVE CHECK-IN")
    return bottom


def _draw_organizer(document: canvas.Canvas, left: float, top: float, organizer: str, website: str | None) -> float:
    height = 14 * mm
    bottom = top - height
    document.setFillColor(_PALE_GRAY)
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.7)
    document.roundRect(left, bottom, _CONTENT_WIDTH, height, 2, fill=1, stroke=1)
    mark_size = 9 * mm
    document.setFillColor(_NAVY)
    document.rect(left, bottom, mark_size, height, fill=1, stroke=0)
    document.setFillColor(colors.HexColor("#FBFCFD"))
    document.setFont("Helvetica-Bold", 9)
    document.drawCentredString(left + mark_size / 2, bottom + height / 2 - 3, _organizer_initials(organizer))
    document.setFillColor(_MUTED)
    document.setFont("Helvetica-Bold", 6.8)
    document.drawString(left + mark_size + 8, top - 12, "PRESENTED BY")
    document.setFillColor(_NAVY)
    document.setFont("Helvetica-Bold", 9.3)
    document.drawString(left + mark_size + 8, top - 26, _single_line(organizer, 68))
    if website:
        document.setFillColor(_MUTED)
        document.setFont("Helvetica", 7.2)
        document.drawRightString(left + _CONTENT_WIDTH - 10, top - 19, _single_line(website, 42))
    return bottom


def _draw_event_card(
    document: canvas.Canvas,
    left: float,
    top: float,
    *,
    event_name: str,
    event_start: str,
    event_end: str | None,
    event_location: str | None,
    event_address: str | None,
    qr_token: str,
) -> float:
    height = 48 * mm
    bottom = top - height
    qr_width = 52 * mm
    left_width = _CONTENT_WIDTH - qr_width
    document.setFillColor(_NAVY)
    document.rect(left, bottom, left_width, height, fill=1, stroke=0)
    document.setFillColor(_WHITE)
    document.rect(left + left_width, bottom, qr_width, height, fill=1, stroke=0)
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.7)
    document.rect(left, bottom, _CONTENT_WIDTH, height, fill=0, stroke=1)
    document.line(left + left_width, bottom, left + left_width, top)

    document.setFillColor(_ORANGE)
    document.rect(left, bottom, 3 * mm, height, fill=1, stroke=0)
    document.setFillColor(colors.HexColor("#BFE5EA"))
    document.setFont("Helvetica-Bold", 7)
    document.drawString(left + 13, top - 14, "EVENT DETAILS")
    document.setStrokeColor(colors.HexColor("#2B526F"))
    document.setLineWidth(0.8)
    document.line(left + 13, top - 20, left + 44, top - 20)
    title_style = ParagraphStyle("event_title", fontName="Helvetica-Bold", fontSize=16.5, leading=18, textColor=_WHITE)
    title = _paragraph(event_name, title_style)
    title_width = left_width - 28
    _, title_height = title.wrap(title_width, 40 * mm)
    title.drawOn(document, left + 13, top - 26 - title_height)

    meta = _event_schedule(event_start, event_end)
    location = _single_line(event_location or "Location to be announced")
    meta_text = f"{meta}<br/>{location}"
    if event_address and _single_line(event_address) != location:
        meta_text += f"<br/>{_single_line(event_address)}"
    meta_style = ParagraphStyle("event_meta", fontName="Helvetica", fontSize=8.8, leading=11.5, textColor=colors.HexColor("#D6E5EF"))
    meta_paragraph = _paragraph(meta_text, meta_style, allow_markup=True)
    meta_paragraph.wrap(title_width, 25 * mm)
    meta_paragraph.drawOn(document, left + 13, bottom + 10)

    qr_png = render_ticket_qr_png(qr_token)
    document.setFillColor(colors.HexColor("#F8FAFC"))
    document.roundRect(left + left_width + 7, bottom + 7, qr_width - 14, height - 14, 3, fill=1, stroke=0)
    document.setFillColor(_TEAL)
    document.setFont("Helvetica-Bold", 6.5)
    document.drawCentredString(left + left_width + qr_width / 2, top - 12, "DIGITAL CHECK-IN")
    qr_size = 30 * mm
    document.drawImage(ImageReader(BytesIO(qr_png)), left + left_width + (qr_width - qr_size) / 2, bottom + 10 * mm, width=qr_size, height=qr_size, preserveAspectRatio=True, mask="auto")
    document.setFillColor(_MUTED)
    document.setFont("Helvetica-Bold", 6.5)
    document.drawCentredString(left + left_width + qr_width / 2, bottom + 5, "SCAN TO CHECK IN")
    return bottom


def _draw_status_strip(document: canvas.Canvas, left: float, top: float, reference: str, grouped: bool) -> float:
    height = 12 * mm
    bottom = top - height
    document.setFillColor(_PALE_NAVY)
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.7)
    document.roundRect(left, bottom, _CONTENT_WIDTH, height, 2, fill=1, stroke=1)
    document.setFillColor(_ORANGE)
    document.roundRect(left, bottom, 4 * mm, height, 2, fill=1, stroke=0)
    document.setFillColor(_NAVY)
    document.setFont("Helvetica-Bold", 8)
    document.drawString(left + 13 * mm, bottom + height / 2 - 3, "GROUP PASS" if grouped else "REGISTRATION CONFIRMED")
    document.setFillColor(_MUTED)
    document.setFont("Helvetica-Bold", 6.2)
    document.drawRightString(left + _CONTENT_WIDTH - 10, bottom + height - 11, "REFERENCE")
    document.setFillColor(_NAVY)
    document.setFont("Helvetica-Bold", 9)
    document.drawRightString(left + _CONTENT_WIDTH - 10, bottom + 9, _single_line(reference, 48))
    return bottom


def _draw_section_label(document: canvas.Canvas, left: float, y: float, label: str) -> None:
    document.setFillColor(_ORANGE)
    document.rect(left, y - 1.5, 3, 8, fill=1, stroke=0)
    document.setFillColor(_TEAL)
    document.setFont("Helvetica-Bold", 7.5)
    document.drawString(left + 7, y, label)


def _draw_detail_table(document: canvas.Canvas, left: float, top: float, rows: list[tuple[str, str, str, str]]) -> float:
    row_height = 12 * mm
    height = row_height * len(rows)
    bottom = top - height
    half = _CONTENT_WIDTH / 2
    document.setFillColor(colors.HexColor("#FBFCFD"))
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.7)
    document.rect(left, bottom, _CONTENT_WIDTH, height, fill=1, stroke=1)
    document.line(left + half, bottom, left + half, top)
    for index in range(1, len(rows)):
        document.line(left, top - index * row_height, left + _CONTENT_WIDTH, top - index * row_height)
    for index, row in enumerate(rows):
        row_top = top - index * row_height
        _draw_field(document, left + 9, row_top - 6, half - 18, row[0], row[1], accent=row[0] == "Participant")
        _draw_field(document, left + half + 9, row_top - 6, half - 18, row[2], row[3], accent=row[2] in {"Ticket", "Registration total"})
    return bottom


def _draw_full_width_details(document: canvas.Canvas, left: float, top: float, fields: list[tuple[str, str]]) -> float:
    row_height = 10 * mm
    height = row_height * len(fields)
    bottom = top - height
    document.setFillColor(colors.HexColor("#FBFCFD"))
    document.setStrokeColor(_BORDER)
    document.rect(left, bottom, _CONTENT_WIDTH, height, fill=1, stroke=1)
    for index, (label, value) in enumerate(fields):
        if index:
            document.line(left, top - index * row_height, left + _CONTENT_WIDTH, top - index * row_height)
        _draw_field(document, left + 9, top - index * row_height - 6, _CONTENT_WIDTH - 18, label, value)
    return bottom


def _draw_field(document: canvas.Canvas, left: float, top: float, width: float, label: str, value: str, *, accent: bool = False) -> None:
    document.setFillColor(_MUTED)
    document.setFont("Helvetica-Bold", 6.3)
    document.drawString(left, top, label.upper())
    font_name = "Helvetica-Bold" if accent else "Helvetica"
    font_size = 9.2 if accent else 8.6
    document.setFillColor(_NAVY if accent else _TEXT)
    document.setFont(font_name, font_size)
    document.drawString(left, top - 11, _fit_text(value, width, font_name, font_size))


def _draw_extras(document: canvas.Canvas, left: float, top: float, extras: list[tuple[str, str]]) -> float:
    row_height = 8 * mm
    visible = extras[:3]
    height = row_height * len(visible)
    bottom = top - height
    document.setFillColor(colors.HexColor("#F8FAFC"))
    document.setStrokeColor(_BORDER)
    document.rect(left, bottom, _CONTENT_WIDTH, height, fill=1, stroke=1)
    for index, (label, value) in enumerate(visible):
        if index:
            document.line(left, top - index * row_height, left + _CONTENT_WIDTH, top - index * row_height)
        document.setFillColor(_TEXT)
        document.setFont("Helvetica", 8.4)
        document.drawString(left + 9, top - index * row_height - 13, _single_line(label, 48))
        document.setFillColor(_NAVY)
        document.setFont("Helvetica-Bold", 8.4)
        document.drawRightString(left + _CONTENT_WIDTH - 9, top - index * row_height - 13, _single_line(value, 34))
    return bottom


def _draw_support_card(
    document: canvas.Canvas,
    left: float,
    top: float,
    *,
    height: float,
    organizer: str,
    organizer_website: str | None,
    organizer_city: str | None,
    organizer_state: str | None,
    rules: list[str],
) -> None:
    bottom = top - height
    document.setFillColor(_PALE_GRAY)
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.7)
    document.roundRect(left, bottom, _CONTENT_WIDTH, height, 2, fill=1, stroke=1)
    _draw_section_label(document, left + 10, top - 12, "EVENT SUPPORT")
    document.setFillColor(_NAVY)
    document.setFont("Helvetica-Bold", 9.2)
    support_width = _CONTENT_WIDTH / 2 - 20
    document.drawString(left + 10, top - 27, _fit_text(organizer, support_width, "Helvetica-Bold", 9.2))
    website = _single_line(organizer_website or "")
    organization_location = ", ".join(value for value in (organizer_city, organizer_state) if value)
    support_meta = " - ".join(value for value in (website, organization_location) if value)
    if support_meta:
        document.setFillColor(_MUTED)
        document.setFont("Helvetica", 7.5)
        document.drawString(left + 10, top - 39, _fit_text(support_meta, support_width, "Helvetica", 7.5))
    document.setFillColor(_MUTED)
    document.setFont("Helvetica", 7.7)
    document.drawString(left + 10, top - 53, "Keep this pass ready. Contact the organizer for event-specific instructions.")
    _draw_section_label(document, left + _CONTENT_WIDTH / 2, top - 12, "AT CHECK-IN")
    _draw_paragraph(document, "Show the QR code above, or give the team your name and registration reference.", left + _CONTENT_WIDTH / 2, top - 24, _CONTENT_WIDTH / 2 - 20, 7.7, 10, _TEXT)

    if rules:
        rules_top = top - 67
        _draw_section_label(document, left + 10, rules_top, "EVENT INSTRUCTIONS")
        for index, rule in enumerate(rules[:4]):
            _draw_paragraph(document, f"- {_single_line(rule, 120)}", left + 10, rules_top - 10 - index * 11, _CONTENT_WIDTH - 20, 7.5, 9, _MUTED)


def _draw_footer(document: canvas.Canvas, left: float, reference: str) -> None:
    footer_y = 10 * mm
    document.setStrokeColor(_BORDER)
    document.setLineWidth(0.5)
    document.line(left + 6, footer_y + 8, left + _CONTENT_WIDTH - 6, footer_y + 8)
    document.setFillColor(_MUTED)
    document.setFont("Helvetica", 7.2)
    document.drawString(left + 6, footer_y, "Ticketing powered by SportPass India")
    document.drawRightString(left + _CONTENT_WIDTH - 6, footer_y, _single_line(reference, 42))


def _draw_lower_section(document: canvas.Canvas, left: float, top: float, label: str, text: str) -> float:
    _draw_section_label(document, left, top, label)
    height = _draw_paragraph(document, text, left, top - 10, _CONTENT_WIDTH, 8.2, 11, _TEXT)
    return top - 10 - height


def _draw_paragraph(document: canvas.Canvas, text: str, left: float, top: float, width: float, font_size: float, leading: float, text_color: colors.Color) -> float:
    style = ParagraphStyle(
        f"inline_{font_size}_{leading}",
        fontName="Helvetica",
        fontSize=font_size,
        leading=leading,
        textColor=text_color,
    )
    paragraph = _paragraph(text, style)
    _, height = paragraph.wrap(width, 1000)
    paragraph.drawOn(document, left, top - height)
    return height


def _paragraph(value: object, style: ParagraphStyle, *, allow_markup: bool = False) -> Paragraph:
    text = str(value or "")
    if not allow_markup:
        text = escape(text).replace("\n", "<br/>")
    return Paragraph(text, style)


def _support_card_height(rules: list[str]) -> float:
    return 34 * mm + (min(len(rules), 4) * 3.4 * mm if rules else 0)


def _event_schedule(start: str, end: str | None) -> str:
    start_dt = _epoch_datetime(start)
    end_dt = _epoch_datetime(end) if end else None
    if start_dt is None:
        return _single_line(start or "Date to be announced")
    if end_dt and start_dt.date() == end_dt.date():
        return f"{start_dt.strftime('%d %b %Y')} - {start_dt.strftime('%I:%M %p')} - {end_dt.strftime('%I:%M %p')}"
    if end_dt:
        return f"{start_dt.strftime('%d %b %Y, %I:%M %p')} - {end_dt.strftime('%d %b %Y, %I:%M %p')}"
    return start_dt.strftime("%d %b %Y, %I:%M %p")


def _epoch_datetime(value: str | None) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        raw = str(value)
        if raw.isdigit():
            return datetime.fromtimestamp(int(raw), tz=_IST)
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(_IST)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _money(amount_paise: int | None, currency: str) -> str:
    if not isinstance(amount_paise, int) or isinstance(amount_paise, bool):
        amount_paise = 0
    code = _single_line(currency or "INR", 6).upper()
    return f"{code} {amount_paise / 100:,.2f}"


def _payment_status(status: str | None) -> str:
    return {
        "free": "No payment required",
        "captured": "Paid and confirmed",
        "confirmed": "Paid and confirmed",
    }.get(status or "", _single_line((status or "Not available").replace("_", " ").title()))


def _status_label(status: str | None) -> str:
    return "CHECKED IN" if status == "checked_in" else "CONFIRMED"


def _organizer_initials(name: str) -> str:
    words = [word for word in name.split() if word]
    return "".join(word[0] for word in words[:2]).upper() or "OR"


def _single_line(value: object, maximum: int = 180) -> str:
    return " ".join(str(value or "").split())[:maximum]


def _fit_text(value: object, width: float, font_name: str, font_size: float) -> str:
    text = _single_line(value)
    if stringWidth(text, font_name, font_size) <= width:
        return text
    suffix = "..."
    while text and stringWidth(text + suffix, font_name, font_size) > width:
        text = text[:-1]
    return f"{text.rstrip()}{suffix}" if text else suffix


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _base64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
