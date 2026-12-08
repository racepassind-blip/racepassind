import pytest

from backend.reference_ids import display_registration_reference, registration_reference, resolve_registration_lookup


def test_registration_reference_is_stable_and_human_safe() -> None:
    reference = registration_reference("registration-123")

    assert reference == registration_reference("registration-123")
    assert reference.startswith("SP-")
    assert len(reference) == 12
    assert all(character not in reference for character in "ILO01")


def test_registration_reference_resolves_to_canonical_lookup() -> None:
    canonical_id = "registration-123"
    reference = registration_reference(canonical_id)
    items = {
        (f"UNIQUE#REGISTRATION_REFERENCE#{reference}", "OWNER"): {
            "registrationId": {"S": canonical_id},
        },
        (f"UNIQUE#REGISTRATION#{canonical_id}", "OWNER"): {
            "registrationId": {"S": canonical_id},
            "registrationReference": {"S": reference},
            "participantId": {"S": "user-1"},
        },
    }

    class Client:
        def get_item(self, **kwargs):
            key = kwargs["Key"]
            return {"Item": items.get((key["PK"]["S"], key["SK"]["S"]))}

    assert resolve_registration_lookup(Client(), "core", reference) == (canonical_id, items[(f"UNIQUE#REGISTRATION#{canonical_id}", "OWNER")])
    assert resolve_registration_lookup(Client(), "core", f" {reference.lower()} ")[0] == canonical_id
    items[(f"UNIQUE#REGISTRATION#{canonical_id}", "OWNER")]["registrationReference"] = {"S": "SP-AAAA-2222"}
    assert resolve_registration_lookup(Client(), "core", reference) is None


def test_legacy_display_does_not_invent_an_unresolvable_reference():
    assert display_registration_reference("legacy-id") == "legacy-id"
    assert display_registration_reference("canonical-id", "SP-AAAA-2222") == "SP-AAAA-2222"


@pytest.mark.parametrize("value", ["", " ", None, 42])
def test_reference_generator_rejects_empty_and_non_text_values(value):
    with pytest.raises(ValueError):
        registration_reference(value)
