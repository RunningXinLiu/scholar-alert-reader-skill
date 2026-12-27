from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from scholar_alert_reader import research_brief as brief
from scholar_alert_reader.connector_window import import_connector
from scholar_alert_reader.triage_feedback import process_feedback


class ResearchBriefTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.out = self.project / "reader_out/weekly-001"
        profiles = self.project / "profiles"
        profiles.mkdir()
        self.kb = self.project / "knowledge_base"
        self.kb.mkdir()
        self.end = int(datetime.now(timezone.utc).timestamp())
        self.start = self.end - 14*86400
        self.header = dict(ids=["a"], start=self.start, end=self.end, pages=1, complete=True,
                           query=f"from:scholaralerts-noreply@google.com after:{self.start} before:{self.end}")
        self.row = dict(id="a", ts=(self.end-1)*1000, titles=2, entries=[
            ["https://doi.org/10.1000/1", "Seismic <b>DAS</b>", "Author", ""],
            ["https://example.org/a", "Dashboard", "Unknown", ""]])
        self.config = {"questions": [dict(name="光纤", priority=2, anchors=["DAS"],
                                           signals=["seismic"], question="方向？", check="标距")]}
        brief.save(profiles/"research_questions.json", self.config)
        brief.save(profiles/"research_profile.json", {"name": "demo"})

    def ingest(self, rows):
        stream = StringIO("\n".join(json.dumps(r) for r in [self.header, *rows]))
        import_connector(self.project, self.out, stream)

    def test_end_to_end(self):
        self.ingest([self.row])
        report_id, num = brief.prepare(self.project, self.out)
        self.assertEqual(num, 1)
        slate = brief.load(self.out / "review_candidates.json")
        paper = slate["candidates"][0]
        self.assertEqual(paper["title"], "Seismic DAS")
        decision = {"report_id": report_id, "lead": "一条候选", "items": [
            dict(id=paper["id"], group="priority", why="观察光纤", check="标距")]}
        report = brief.publish(self.out, decision)
        self.assertIn("仅题录", report.read_text())
        self.assertIn("去重 2 篇", report.read_text())
        self.assertFalse((self.kb / "library.json").exists())
        self.assertFalse((self.project / "profiles/seen_papers.json").exists())
        batch = brief.load(self.out / "manifest.json")
        self.assertEqual(batch["items"][0]["number"], 1)
        process_feedback(self.kb, batch, {"report_id": report_id, "actions": [
            {"number": 1, "projects": ["项目A"]}]}, apply=True)
        self.assertEqual(brief.load(self.kb/"feedback.json")["papers"][paper["id"]]["projects"], ["项目A"])
        with self.assertRaises(ValueError):
            brief.publish(self.out, decision)

    def test_rejects_partial_before_any_write(self):
        for rows in ([], [self.row, self.row], [{**self.row, "titles": 3}],
                     [{**self.row, "ts": self.end*1000}]):
            with self.assertRaises(ValueError):
                self.ingest(rows)
        self.assertFalse(self.out.exists())

    def test_stale_and_tampered(self):
        self.ingest([self.row])
        with self.assertRaises(ValueError):
            brief.read_window(self.out, datetime.now().astimezone()+timedelta(days=1))
        (self.out/"window_papers.json").write_text("[]")
        with self.assertRaises(ValueError):
            brief.prepare(self.project, self.out)

    def test_limits_and_no_quota(self):
        options = [{"id": str(i), "topics": ["光纤"]} for i in range(4)]
        slate = dict(report_id="x", candidates=options)
        pick = [dict(id=p["id"], group="priority", why="A", check="B") for p in options]
        self.assertEqual(brief.choose(slate, dict(report_id="x", items=[])), [])
        for bad in (pick, pick[:1]*2, [{**pick[0], "id":"wrong"}], [{**pick[0], "title":"forged"}]):
            with self.assertRaises(ValueError):
                brief.choose(slate, dict(report_id="x", items=bad))

    def test_expiring_preference_and_no_repeat(self):
        p = dict(id="x", title="seismic DAS", is_new=True, score=4, tier="Skim")
        now = datetime.now().date()
        fb = dict(topic_preferences=[dict(term="光纤", direction="less", until=str(now+timedelta(days=1)))])
        first = brief.shortlist([p], self.config, fb, now, set())[0][0]
        next_day = brief.shortlist([p], self.config, fb, now+timedelta(days=1), set())[0][0]
        self.assertGreater(next_day["relevance"], first["relevance"])
        self.assertEqual(brief.shortlist([p], self.config, fb, now, {"x"})[0], [])

    def test_due_reminder_even_outside_current_window(self):
        brief.save(self.kb/"feedback.json", {"papers":{"old":{"title":"Earlier paper", "defer_until":"2001-01-01"}}})
        self.ingest([self.row])
        rid, _ = brief.prepare(self.project, self.out)
        report = brief.publish(self.out, {"report_id":rid, "lead":"没有优先项", "items":[]})
        self.assertIn("Earlier paper", report.read_text())
        self.assertIn("没有足够依据", report.read_text())
        self.assertEqual(len(brief.load(self.out/"manifest.json")["history"]), 2)

    def test_checked_passage_must_link_same_paper(self):
        self.ingest([self.row])
        rid, _ = brief.prepare(self.project, self.out)
        slate = brief.load(self.out/"review_candidates.json")
        pid = slate["candidates"][0]["id"]
        item = dict(id=pid, group="priority", why="待验证", check="核对", checked=dict(
            url="https://doi.org/10.1000/different", locator="表 3"))
        with self.assertRaises(ValueError):
            brief.choose(slate, dict(report_id=rid, items=[item]))
        item["checked"]["url"] = "https://doi.org/10.1000/1"
        result = brief.publish(self.out, dict(report_id=rid, items=[item],lead="方法对比"))
        self.assertIn("已核对正文 · 表 3", result.read_text())
