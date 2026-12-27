"""Offline regression tests for report-scoped feedback."""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scholar_alert_reader import core
from scholar_alert_reader.library.status import reading_labels, reading_status
from scholar_alert_reader.triage_feedback import active_preferences, is_deferred, process_feedback


class TriageFeedbackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.kb = Path(temp.name) / "kb"
        self.path = self.kb / "feedback.json"
        self.today = date(2026, 12, 27)
        self.manifest = {
            "report_id": "week-a",
            "items": [
                {"number": 1, "id": "x", "title": "First"},
                {"number": 2, "id": "y", "title": "Second", "url": "https://example.org/y"},
                {"number": 3, "id": "z", "title": "Third"},
            ],
        }

    def process(self, *, apply=True, **changes):
        return process_feedback(
            self.kb, self.manifest, {"report_id": "week-a", **changes},
            apply=apply, today=self.today,
        )

    def test_preview_and_apply_resolve_references_and_keep_feedback_independent(self):
        actions = [
            {"number": 1, "status": "interested", "projects": ["面波"], "tags": ["对照"]},
            {"id": "y", "defer_until": "2027-01-03"},
            {"number": 3, "id": "z", "reading_status": "read", "similar": "more"},
        ]
        preview = self.process(actions=actions, apply=False)
        self.assertFalse(self.kb.exists())
        self.assertFalse(preview["applied"])
        self.assertEqual(preview["actions"][1]["number"], 2)
        self.assertEqual(preview["actions"][2]["title"], "Third")
        self.assertTrue(self.process(actions=actions)["applied"])
        feedback = core.load_feedback(self.path)
        rows = feedback["papers"]
        self.assertEqual(rows["x"]["projects"], ["面波"])
        self.assertEqual(reading_labels({"id": "x"}, feedback), ["对照"])
        self.assertEqual(rows["x"]["status"], "interested")
        self.assertEqual(rows["y"]["signals"], {})
        self.assertEqual(rows["y"]["status"], "neutral")
        self.assertTrue(is_deferred(rows["y"], self.today))
        self.assertFalse(is_deferred(rows["y"], date(2027, 1, 3)))
        self.assertEqual(reading_status({"id": "z"}, feedback), "read")
        self.assertTrue(rows["z"]["signals"]["more_like_this"])
        self.process(actions=[{"number": 2, "reading_status": "read", "defer_until": None},
                              {"number": 3, "similar": "clear"}])
        rows = core.load_feedback(self.path)["papers"]
        self.assertNotIn("defer_until", rows["y"])
        self.assertEqual(rows["y"]["signals"], {})
        self.assertFalse(rows["z"]["signals"]["more_like_this"])

    def test_preserve_legacy_feedback_labels_and_notes_on_retry(self):
        data = core.empty_feedback()
        data["papers"]["x"] = {
            "id": "x", "status": "neutral", "url": "https://example.org/x", "signals": {"custom": 1},
            "labels": ["existing"], "note": "original", "priority_override": "skim",
        }
        data["terms"] = [{"term": "custom-term"}]
        core.save_json(self.path, data)
        action = {"id": "x", "projects": ["project"], "tags": ["tag"], "note": "one more"}
        for _ in range(2):
            self.process(actions=[action])
        feedback = core.load_feedback(self.path)
        self.assertEqual(feedback["terms"], data["terms"])
        row = feedback["papers"]["x"]
        self.assertEqual(row["url"], "https://example.org/x")
        self.assertEqual(row["signals"], {"custom": 1})
        self.assertEqual(row["priority_override"], "skim")
        self.assertEqual(row["labels"], ["existing", "tag"])
        self.assertEqual(row["projects"], ["project"])
        self.assertEqual(row["note"], "original\none more")

    def test_preference_only_override_expiry_and_clear(self):
        long_term = {"term": "DAS", "direction": "more"}
        temporary = {"term": "das", "direction": "less", "until": "2027-01-01"}
        self.process(topic_preferences=[long_term])
        result = self.process(topic_preferences=[temporary])
        self.assertEqual(result["active_preferences"], [temporary])
        feedback = core.load_feedback(self.path)
        self.assertEqual(feedback["papers"], {})
        self.assertEqual(feedback["terms"], [])
        self.assertEqual(active_preferences(feedback, date(2027, 1, 1)), [{**long_term, "until": None}])
        self.process(topic_preferences=[{"term": "DaS", "direction": "clear"}])
        self.assertEqual(active_preferences(core.load_feedback(self.path)), [])

    def test_invalid_batches_keep_store_byte_identical(self):
        self.process(actions=[{"id": "x", "status": "interested"}])
        original = self.path.read_bytes()
        first = {"id": "x", "status": "archive"}
        for invalid in (
            {"number": 2, "id": "z", "status": "archive"},
            {"number": 1, "note": "duplicate"},
            {"id": "foreign", "note": "unknown"},
            {"number": True, "reading_status": "unread"},
            {"number": 2, "defer_until": "2026-12-27"},
            {"number": 2, "defer_until": "2027-02-29"},
            {"id": "y", "tags": "bad"},
            {"id": "y", "reading_status": "proposed"},
            {"id": "y", "unknown": "bad"},
            {"id": "y", "status": ["archive"]},
            {"id": "y"},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.process(actions=[first, invalid])
            self.assertEqual(original, self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.process(report_id="another-week", actions=[first])
        with self.assertRaises(ValueError):
            self.process(actions=[first], topic_preferences=[{"term": "DAS", "direction": "other"}])
        self.manifest["items"][1]["number"] = 1
        with self.assertRaises(ValueError):
            self.process(actions=[first])
        self.assertEqual(original, self.path.read_bytes())

    def test_reject_corruption_and_preserve_store_if_commit_fails(self):
        self.kb.mkdir()
        self.path.write_bytes(b'{"papers":')
        with self.assertRaises(ValueError):
            self.process(actions=[{"id": "x", "similar": "less"}])
        self.assertEqual(self.path.read_bytes(), b'{"papers":')
        core.save_json(self.path, core.empty_feedback())
        original = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("write failed")), self.assertRaises(OSError):
            self.process(actions=[{"id": "x", "similar": "less"}])
        self.assertEqual(original, self.path.read_bytes())
        self.assertEqual(list(self.kb.iterdir()), [self.path])


if __name__ == "__main__":
    unittest.main()
