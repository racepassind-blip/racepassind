import json
import unittest
from app.services.addon_brief import validate, render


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
