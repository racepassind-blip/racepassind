import pytest

from app.services.registration_config_service import normalize_field_config, normalize_team_field_config


SIZE_OPTIONS = ["XS", "S", "M", "L", "XL", "XXL"]


def test_jersey_field_keeps_stable_id_but_accepts_custom_participant_label():
    normalized = normalize_field_config({
        "fields": [
            {"id": "full_name", "label": "Full name", "predefined": True},
            {"id": "email", "label": "Email", "predefined": True, "required": True},
            {"id": "jersey_size", "label": "T-shirt size", "predefined": True, "options": SIZE_OPTIONS},
        ]
    })

    size_field = next(field for field in normalized["fields"] if field["id"] == "jersey_size")
    assert size_field["label"] == "T-shirt size"
    assert size_field["type"] == "select"
    assert size_field["options"] == SIZE_OPTIONS


def test_other_predefined_labels_remain_canonical():
    normalized = normalize_field_config({
        "fields": [
            {"id": "full_name", "label": "Participant", "predefined": True},
            {"id": "email", "label": "Contact email", "predefined": True, "required": True},
        ]
    })

    assert [field["label"] for field in normalized["fields"]] == ["Full name", "Email"]


def test_team_jersey_field_accepts_custom_participant_label():
    normalized = normalize_team_field_config({
        "main_registrant_fields": [
            {"id": "team_name", "label": "Team name", "predefined": True},
        ],
        "participant_fields": [
            {"id": "full_name", "label": "Full name", "predefined": True},
            {"id": "jersey_size", "label": "Kit size", "predefined": True, "options": SIZE_OPTIONS},
        ],
    })

    size_field = next(field for field in normalized["participant_fields"] if field["id"] == "jersey_size")
    assert size_field["label"] == "Kit size"


@pytest.mark.parametrize("label", ["", " " ])
def test_custom_jersey_label_cannot_be_blank(label):
    with pytest.raises(ValueError, match="Label for jersey_size is invalid"):
        normalize_field_config({
            "fields": [
                {"id": "full_name", "label": "Full name", "predefined": True},
                {"id": "email", "label": "Email", "predefined": True, "required": True},
                {"id": "jersey_size", "label": label, "predefined": True, "options": SIZE_OPTIONS},
            ]
        })
