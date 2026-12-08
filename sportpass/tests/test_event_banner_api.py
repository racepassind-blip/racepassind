from types import SimpleNamespace

from backend.api import event as event_api


def _public_event_view(compatibility: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(
        event_id="event-1",
        organization_id="org-1",
        name="Asha 5K",
        sport="running",
        starts_at_epoch=2_000,
        ends_at_epoch=4_000,
        registration_start_epoch=1_100,
        registration_end_epoch=1_900,
        registration_open=True,
        capacity=500,
        ticket_id="ticket-1",
        ticket_name="5K Entry",
        ticket_price_paise=50_000,
        sportpass_fee_paise=0,
        fee_bearer="participant",
        participant_payable_paise=50_000,
        currency="INR",
        status="published",
        version=3,
        confirmed_participants=12,
        compatibility=compatibility,
    )


def test_public_event_banner_url_is_refreshed_from_durable_s3_key(monkeypatch):
    monkeypatch.setenv("EVENT_MEDIA_BUCKET", "event-media-test")
    monkeypatch.setenv("EVENT_MEDIA_SIGNED_URL_TTL_SECONDS", "900")

    class FakeS3:
        def generate_presigned_url(self, operation, *, Params, ExpiresIn):
            assert operation == "get_object"
            assert Params == {"Bucket": "event-media-test", "Key": "events/org-1/event-1/banner.png"}
            assert ExpiresIn == 900
            return "https://signed.example/fresh-banner"

    view = _public_event_view({
        "description": "Public event description",
        "bannerKey": "events/org-1/event-1/banner.png",
        "bannerUrl": "https://signed.example/expired-banner",
    })

    payload = event_api._public_view(view, s3_client=FakeS3())

    assert payload["compatibility"]["bannerUrl"] == "https://signed.example/fresh-banner"
    assert "bannerKey" not in payload["compatibility"]
