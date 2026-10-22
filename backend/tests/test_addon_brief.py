import json
import unittest
from app.services.addon_brief import validate, render, validate_brief


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.items = [{"id": "a", "name": "Extra breakfast", "quantity": 3, "registrations": 2, "options": []}]

    def test_facts_keep_quantity_distinct(self):
        text = render(7, self.items)
        self.assertIn("2 registrations selected 3 units", text)
        self.assertIn("volunteers", text)

    def test_valid_actions(self):
        self.assertEqual(validate(json.dumps({"items": [{"id": "a", "actions": ["food", "team"]}]}), self.items), {"a": ["food", "team"]})

    def test_reject_invented_and_duplicate_content(self):
        for rows in [[{"id": "unknown", "actions": ["food"]}], [{"id": "a", "actions": ["buy 45 shirts"]}], [{"id": "a", "actions": ["variants"]}], [{"id": "a", "actions": ["food"]}] * 2, []]:
            with self.assertRaises(ValueError):
                validate(json.dumps({"items": rows}), self.items)

    def test_variation_facts_and_empty(self):
        self.items[0]["options"] = [{"option": "M", "count": 3}]
        self.assertIn("M: 3", render(7, self.items))
        self.assertIn("No confirmed", render(7, []))

    def test_plain_brief_accepts_only_supplied_facts(self):
        text = validate_brief(
            "7 participants are confirmed. Extra breakfast was selected by 2 registrations for 3 units.\n\n"
            "Next actions:\n- Prepare 3 portions and use the selection list at handover.\n\n"
            "Keep in mind:\n- Confirm any separate volunteer requirement.",
            7,
            self.items,
        )
        self.assertIn("Prepare 3", text)
        with self.assertRaises(ValueError):
            validate_brief("7 participants selected Extra breakfast and 45 shirts.", 7, self.items)
        with self.assertRaises(ValueError):
            validate_brief("Confirm breakfast orders for all participants and prepare 3 Extra breakfast.", 7, self.items)
        self.assertIn("1.", validate_brief("Extra breakfast: 3 units.\n1. Prepare the portions.\n2. Use the selection list.", 7, self.items))
