"""Exercise the portable research brief entry points with synthetic input."""

import json
from datetime import datetime
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class BriefCliTests(unittest.TestCase):
    def test_init_keeps_existing_questions_and_connector_runs_without_project_wrapper(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            profiles = project / "profiles"
            profiles.mkdir()
            (profiles / "research_profile.json").write_text('{"name": "test"}')
            cli = [sys.executable, "-m", "scholar_alert_reader.research_brief", "--project", tmp]
            subprocess.run(cli + ["init-questions"], check=True, capture_output=True)
            path = profiles / "research_questions.json"
            template = Path(__file__).resolve().parents[1] / "examples/research_questions.json"
            self.assertEqual(path.read_bytes(), template.read_bytes())
            original = path.read_bytes() + b"\n"
            path.write_bytes(original)
            again = subprocess.run(cli + ["init-questions"], capture_output=True)
            self.assertNotEqual(again.returncode, 0)
            self.assertEqual(path.read_bytes(), original)
            end = int(datetime.now().timestamp())
            start = end - 14 * 86400
            query = f"from:scholaralerts-noreply@google.com after:{start} before:{end}"
            meta = dict(ids=["1"], start=start, end=end, pages=1, complete=True, query=query)
            row = dict(id="1", ts=(end - 1)*1000, titles=1,
                       entries=[["https://example.org/1", "Tree canopy and nighttime heat", "", ""]])
            subprocess.run(cli + ["connector", "weekly-demo"], check=True, capture_output=True,
                           text=True, input=json.dumps(meta) + "\n" + json.dumps(row))
            candidates = project / "reader_out" / "weekly-demo" / "review_candidates.json"
            self.assertEqual(len(json.loads(candidates.read_bytes())["candidates"]), 1)
            self.assertFalse((profiles / "seen_papers.json").exists())
