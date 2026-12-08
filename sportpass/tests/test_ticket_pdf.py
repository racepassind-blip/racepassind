from __future__ import annotations

from reportlab.pdfbase.pdfmetrics import stringWidth

from backend.ticket_pdf import _fit_text, render_ticket_pdf, render_ticket_qr_png, signed_ticket_token, verify_ticket_token


def test_ticket_token_is_signed_and_pdf_contains_a_rendered_ticket():
    token = signed_ticket_token(ticket_id="ticket-1", registration_id="registration-1", version=1, secret="s" * 32)
    assert verify_ticket_token(token, secret="s" * 32)["registrationId"] == "registration-1"
    assert verify_ticket_token(token + "x", secret="s" * 32) is None

    pdf = render_ticket_pdf(
        event_name="Asha 5K",
        event_start="1700000000",
        ticket_name="5K Entry",
        participant_name="Asha Rao",
        order_id="order-1",
        ticket_id="ticket-1",
        qr_token=token,
    )
    assert pdf.startswith(b"%PDF")
    assert len(pdf) > 1_000
    assert render_ticket_qr_png(token).startswith(b"\x89PNG")


def test_ticket_field_text_is_trimmed_to_its_available_width():
    value = _fit_text("SportPass India Events and Experiences Private Limited", 160, "Helvetica-Bold", 9.2)

    assert value.endswith("...")
    assert stringWidth(value, "Helvetica-Bold", 9.2) <= 160
