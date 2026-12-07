"""Signed ticket payloads and PDF rendering for the ticket worker."""

from __future__ import annotations

import base64
from io import BytesIO
import hashlib
import hmac
import json
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas
import qrcode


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
) -> bytes:
    qr_png = render_ticket_qr_png(qr_token)

    output = BytesIO()
    document = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    document.setTitle(f"SportPass ticket {ticket_id}")
    document.setAuthor("SportPass India")
    document.setFont("Helvetica-Bold", 22)
    document.drawString(56, height - 76, "SportPass India")
    document.setFont("Helvetica-Bold", 18)
    document.drawString(56, height - 120, _single_line(event_name))
    document.setFont("Helvetica", 12)
    document.drawString(56, height - 148, f"{_single_line(ticket_name)} · {_single_line(event_start)}")
    document.setFont("Helvetica-Bold", 14)
    document.drawString(56, height - 210, "Participant")
    document.setFont("Helvetica", 13)
    document.drawString(56, height - 234, _single_line(participant_name))
    document.setFont("Helvetica-Bold", 14)
    document.drawString(56, height - 286, "Order")
    document.setFont("Helvetica", 11)
    document.drawString(56, height - 308, _single_line(order_id))
    document.drawImage(ImageReader(BytesIO(qr_png)), width - 220, height - 390, width=150, height=150, preserveAspectRatio=True, mask="auto")
    document.setFont("Helvetica", 9)
    document.drawString(56, 72, "Present this ticket at check-in. Cancelled registrations are not valid for admission.")
    document.drawString(56, 54, f"Ticket ID: {_single_line(ticket_id)}")
    document.showPage()
    document.save()
    return output.getvalue()


def render_ticket_qr_png(qr_token: str) -> bytes:
    """Render the opaque signed ticket credential as a private PNG asset."""

    qr = qrcode.make(qr_token)
    output = BytesIO()
    qr.save(output, format="PNG")
    return output.getvalue()


def _base64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _base64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _single_line(value: str) -> str:
    return " ".join(value.split())[:180]
