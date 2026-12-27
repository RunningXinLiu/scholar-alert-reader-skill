"""Offline API/connector tests. No live mailbox, user project or OAuth files."""
import base64
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from scholar_alert_reader import core, coverage


def paper(title, url=""):
    return core.Paper(core.stable_id(title), title, "", "", url, "", "", "", [], 1)


def raw_message(*rows):
    msg = EmailMessage()
    msg["From"] = core.SCHOLAR_SENDER
    msg["Subject"] = "Google Scholar Alert: Test"
    body = "".join(
        f'<h3><a href="{url}" class="gse_alrt_title">{title}</a></h3>'
        '<div style="color:#006621">Demo 2025</div>'
        '<div class="gse_alrt_sni">Demo snippet</div>'
        for title, url in rows
    )
    msg.set_content(body, subtype="html")
    return {"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}


def counts():
    end = datetime.now(timezone.utc).replace(microsecond=0)
    start = end - timedelta(days=14)
    return coverage.connector_counts(
        query=f"from:{core.SCHOLAR_SENDER} after:{int(start.timestamp())} before:{int(end.timestamp())}",
        start=start, end=end, matched=1, read=1, failed=0, pages=1, pagination_complete=True,
    )


class WindowTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.out = self.project / "reader_out" / "daily"
        self.profile = self.project / "profiles" / "research_profile.json"
        self.state = self.profile.with_name("seen_papers.json")
        core.save_json(self.profile, {"name": "test"})
        self.service = Mock()
        self.api = self.service.users.return_value.messages.return_value

    def ingest(self, messages, *, incremental=True):
        self.api.list.return_value.execute.return_value = {
            "messages": [{"id": str(i)} for i in range(len(messages))]
        }
        self.api.get.return_value.execute.side_effect = messages
        args = core.build_parser().parse_args([
            "daily" if incremental else "run", "--source-gmail", "--since-days", "14",
            "--profile", str(self.profile), "--out-dir", str(self.out),
            *([] if incremental else ["--no-kb-update"]),
        ])
        with patch.object(core, "gmail_service", return_value=self.service):
            (core.run_daily if incremental else core.run)(args)
        summary = core.load_json(self.out / "summary.json")
        raw = (self.out / "window_papers.json").read_bytes()
        return coverage.validate_window(summary, raw), summary

    def test_daily_keeps_all_and_preserves_seen_identity(self):
        rows, summary = self.ingest([raw_message(
            ("Multi-mode", "https://doi.org/10.1000/ABC?ref=demo"),
            ("Same DOI", "https://example.org/doi/full/10.1000%2Fabc"),
            ("Multi mode", "https://example.org/title"),
            ("Other", "https://example.org/2"),
        )])
        self.assertEqual(summary["new_papers_before_state_filter"], 2)
        self.assertEqual(sum(row["occurrences"] for row in rows), 4)
        self.assertEqual(len(core.load_json(self.out / "papers.json")), 2)
        first_id = next(row["id"] for row in rows if row["occurrences"] == 3)
        rows, summary = self.ingest([raw_message(
            ("Changed title", "https://doi.org/10.1000/abc"),
            ("Other", "https://example.org/2"),
            ("Another paper", "https://example.org/3"),
        )])
        self.assertEqual(summary["new_papers_before_state_filter"], 1)
        self.assertEqual(summary["unique_papers_before_state_filter"], 3)
        self.assertEqual(len(core.load_json(self.out / "papers.json")), 1)
        self.assertEqual(next(row["id"] for row in rows if row["title"] == "Changed title"), first_id)
        rows, summary = self.ingest([raw_message(("Same DOI", "https://example.org/4"))])
        self.assertEqual(summary["new_papers_before_state_filter"], 0)
        self.assertEqual(rows[0]["id"], first_id)
        self.assertEqual(core.load_json(self.out / "papers.json"), [])

    def test_preserves_different_dois_for_same_title_and_unicode_titles(self):
        rows, summary = self.ingest([raw_message(
            ("Review", "https://doi.org/10.1000/a"),
            ("Review", "https://doi.org/10.1000/b"),
            ("面波反演", "https://example.org/x"),
            ("地震定位", "https://example.org/y"),
        )])
        self.assertEqual(len({r["id"] for r in rows}), 4)
        self.assertEqual(summary["new_papers_before_state_filter"], 4)
        _, summary = self.ingest([raw_message(("Review", "https://doi.org/10.1000/c"))])
        self.assertEqual(summary["new_papers_before_state_filter"], 1)

    def test_ambiguous_title_does_not_join_or_repeat_distinct_dois(self):
        entries = [("Review", "https://example.org/no-doi"),
                   ("Review", "https://doi.org/10.1000/a"), ("Review", "https://doi.org/10.1000/b")]
        rows, summary = self.ingest([raw_message(*entries)])
        self.assertEqual(summary["new_papers_before_state_filter"], 3)
        repeated, summary = self.ingest([raw_message(*reversed(entries))])
        self.assertEqual(summary["new_papers_before_state_filter"], 0)
        self.assertEqual({r["url"]: r["id"] for r in rows}, {r["url"]: r["id"] for r in repeated})

    def test_legacy_empty_title_id_is_reconstructed_per_unicode_title(self):
        # Old snapshots have two different Chinese titles under the same ASCII hash.
        legacy_id = "da39a3ee5e6b"
        titles = ["面波反演", "地震定位"]
        history = self.project / "reader_out" / "weekly-legacy"
        core.save_json(self.state, {"seen_ids": [legacy_id]})
        core.save_json(history / "summary.json", {
            "source": "Gmail", "query": coverage.QUERY, "messages": 1,
            "messages_read": 1, "messages_failed": 0, "unique_papers": 2,
        })
        records = [asdict(paper(t)) for t in titles]
        self.assertEqual({p["id"] for p in records}, {legacy_id})
        core.save_json(history / "papers.json", records)
        results = []
        for order in (titles, list(reversed(titles))):
            rows, summary = coverage.build_window(
                [paper(t) for t in order + ["震源机制"]], project_dir=self.project, source_counts=counts(),
            )
            self.assertEqual(summary["new_papers_before_state_filter"], 1)
            self.assertEqual([p.title for p in rows if p.is_new], ["震源机制"])
            self.assertNotIn(legacy_id, {p.id for p in rows})
            self.assertEqual(len({p.id for p in rows}), 3)
            results.append({p.title: p.id for p in rows})
        self.assertEqual(*results)

    def test_publisher_path_suffixes_preserve_real_doi_segments(self):
        for url, canonical in [
            ("academic.oup.com/gji/advance-article-pdf/doi/10.1093/gji/demo001/12345678/demo001.pdf",
             "10.1093/gji/demo001"),
            ("academic.oup.com/gji/advance-article/doi/10.1093/gji/demo001/12345678", "10.1093/gji/demo001"),
            ("pubs.geoscienceworld.org/ssa/bssa/article-pdf/doi/10.1785/0000000001/7654321/demo.pdf",
             "10.1785/0000000001"),
            ("pubs.geoscienceworld.org/ssa/bssa/article-abstract/doi/10.1785/0000000001", "10.1785/0000000001"),
            ("www.frontiersin.org/journals/earth-science/articles/10.3389/demo.0000.1234567/pdf",
             "10.3389/demo.0000.1234567"),
            ("www.frontiersin.org/articles/10.3389/demo.0000.1234567/full", "10.3389/demo.0000.1234567"),
            ("iopscience.iop.org/article/10.1088/0000-0000/1111/1/000001/pdf", "10.1088/0000-0000/1111/1/000001"),
            ("www.geophysics.cn/cn/article/pdf/preview/10.12431/ISSN.0000-0000.0000-0001.pdf",
             "10.12431/issn.0000-0000.0000-0001"),
            ("www.dzkx.org/article/doi/10.18654/0000-0000/0000.01.01", "10.18654/0000-0000/0000.01.01"),
            ("doi.org/10.1234/manuscript/000001", "10.1234/manuscript/000001"),
            ("example.org/article-pdf/doi/10.1000/path/123456/test.pdf", "10.1000/path/123456/test.pdf"),
            ("example.org/10.1000/path/pdf", "10.1000/path/pdf"),
        ]:
            with self.subTest(url=url):
                record = {"url": "https://" + url}
                self.assertEqual(coverage.record_doi(record), canonical)
                record["metadata"] = {"gmail": {"doi": url[url.index("10."):].lower()}}
                self.assertEqual(coverage.record_doi(record), canonical)

    def test_publisher_pdf_and_doi_link_deduplicate_across_titles(self):
        rows, report = self.ingest([raw_message(
            ("Title", "https://pubs.geoscienceworld.org/ssa/bssa/article-pdf/doi/10.1785/0000000001/7654321/demo.pdf"),
            ("Variant title", "https://doi.org/10.1785/0000000001"),
        )])
        self.assertEqual(report["unique_papers_before_state_filter"], 1)
        self.assertEqual(rows[0]["occurrences"], 2)
        self.assertEqual(coverage.record_doi(rows[0]), "10.1785/0000000001")

    def test_missing_snippet_does_not_swallow_next_paper(self):
        msg = EmailMessage()
        msg["From"] = core.SCHOLAR_SENDER
        msg.set_content("""
            <h3><a href="https://example.org/a" class="gse_alrt_title">Without snippet</a></h3>
            <div style="color:#006621">Author A</div>
            <div style="width:auto"><table><tr><td>Actions</td></tr></table></div>
            <h3><a class="gse_alrt_title" href='https://example.org/b'>With <b>snippet</b></a></h3>
            <div style="color: #006621">Author B</div>
            <div class="gse_alrt_sni">Second paper only</div>
            <h3><a href="https://example.org/c" class="gse_alrt_title">Title only</a></h3>
        """, subtype="html")
        rows, summary = self.ingest([{"raw": base64.urlsafe_b64encode(msg.as_bytes()).decode()}])
        self.assertEqual(summary["source_counts"]["entries"], 3)
        self.assertEqual({r["title"]: (r["authors_source"], r["snippet"]) for r in rows}, {
            "Without snippet": ("Author A", ""), "With snippet": ("Author B", "Second paper only"),
            "Title only": ("", ""),
        })

    def test_incomplete_retrieval_does_not_advance_existing_state(self):
        self.ingest([raw_message(("Existing", "https://example.org"))])
        before = self.state.read_bytes(), (self.out / "summary.json").read_bytes()
        for bad in (TimeoutError(), {"raw": "%%%!"}, raw_message(), {}):
            with self.assertRaisesRegex(RuntimeError, "Incomplete Gmail"):
                self.ingest([raw_message(("New", "https://example.org/2")), bad])
            self.assertEqual(before, (self.state.read_bytes(), (self.out / "summary.json").read_bytes()))

    def test_run_with_no_updates_and_empty_window(self):
        rows, summary = self.ingest([], incremental=False)
        self.assertEqual(rows, [])
        self.assertEqual(summary["source_counts"]["gmail_message_ids"], 0)
        self.assertFalse(self.state.exists())
        self.assertFalse((self.project / "knowledge_base" / "library.json").exists())

    def test_connector_legacy_and_validated_history_does_not_seed_fresh_content(self):
        for folder, title, failed in [("connector-legacy", "Old", None),
                                      ("weekly-incomplete", "Other", 1),
                                      ("connector-unknown", "Other", None)]:
            path = self.project / "reader_out" / folder
            summary = {"query": coverage.QUERY, "messages": 1, "messages_read": 1,
                       "unique_papers": 1, "source": "Gmail"}
            if folder == "connector-legacy":
                summary["source"] = "Codex Gmail connector; all pages and messages read"
            if failed is not None:
                summary["messages_failed"] = failed
            core.save_json(path / "summary.json", summary)
            core.save_json(path / "papers.json", [asdict(paper(title))])
        rows, summary = coverage.build_window(
            [paper("Old"), paper("Other", "https://doi.org/10.1000/x")],
            project_dir=self.project, source_counts=counts(),
        )
        self.assertEqual(summary["new_papers_before_state_filter"], 1)
        self.assertEqual(summary["baseline_snapshots"], ["connector-legacy"])
        folder = self.project / "reader_out" / "weekly-now"
        coverage.write_window(folder, rows, summary)
        self.assertFalse(self.state.exists())
        self.assertEqual(len(coverage.validate_window(summary, (folder / "window_papers.json").read_bytes())), 2)
        records, report = self.ingest([raw_message(("Changed", "https://doi.org/10.1000/x"))], incremental=False)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["title"], "Changed")
        self.assertEqual(report["new_papers_before_state_filter"], 0)
        self.assertFalse(self.state.exists())

    def test_rejects_mixed_or_incomplete_window(self):
        rows, summary = coverage.build_window([paper("Demo")], project_dir=self.project, source_counts=counts())
        coverage.write_window(self.out, rows, summary)
        payload = (self.out / "window_papers.json").read_bytes()
        with self.assertRaises(ValueError):
            coverage.validate_window(summary, payload + b" ")
        for name, value in [
            ("gmail_failed", 1), ("gmail_raw_messages", 0), ("gmail_limited", 1),
            ("gmail_query", coverage.QUERY + " case"), ("gmail_pagination_complete", False),
            ("gmail_since_days", 13), ("gmail_pages", 0), ("gmail_window_start", "2025-01-01"),
            ("entries", 2),
        ]:
            invalid = {**summary, "source_counts": {**summary["source_counts"], name: value}}
            with self.subTest(name=name), self.assertRaises(ValueError):
                coverage.validate_window(invalid, payload)

    def test_absolute_api_window_checked_before_write_and_used_for_future_runs(self):
        source = counts()
        rows, summary = coverage.build_window(
            [paper("Prior alert")], project_dir=self.project, source_counts=source,
        )
        summary["source"] = coverage.API
        for invalid in ({"gmail_failed": 1}, {"gmail_query": source["gmail_query"] + " extra"}):
            report = {**summary, "source_counts": {**source, **invalid}}
            with self.assertRaises(ValueError):
                coverage.write_window(self.out, rows, report, snapshot_only=True)
            self.assertFalse(self.out.exists())
        coverage.write_window(self.out, rows, summary, snapshot_only=True)
        core.save_json(self.out / "summary.json", summary)
        fresh, report = coverage.build_window(
            [paper("Prior alert")], project_dir=self.project, source_counts=counts(),
        )
        self.assertFalse(fresh[0].is_new)
        self.assertEqual(report["baseline_snapshots"], ["daily"])

    def test_torn_daily_cache_does_not_block_a_new_complete_run(self):
        self.ingest([raw_message(("Paper A", "https://example.org/a"))])
        (self.out/"window_papers.json").write_bytes(b"[]")
        rows, summary = coverage.build_window(
            [paper("Paper A"), paper("Paper B")], project_dir=self.project, source_counts=counts(),
        )
        self.assertEqual([p.title for p in rows if p.is_new], ["Paper B"])
        self.assertEqual(summary["baseline_snapshots"], [])
        self.assertTrue(summary["baseline_warnings"])
        self.out.rename(self.out.with_name("weekly-corrupted"))
        with self.assertRaises(ValueError):
            coverage.build_window([paper("Paper A")], project_dir=self.project, source_counts=counts())

    def test_quota_retry_once_but_not_permission_errors(self):
        class Failure(Exception):
            resp = Mock(status=403)
            resp.get.return_value = "2"
            content = b"Quota exceeded per minute"
        request = Mock()
        request.execute.side_effect = [Failure(), {"ok": True}]
        with patch("scholar_alert_reader.core.time.sleep") as sleep:
            self.assertTrue(core._gmail_execute(request, 2)["ok"])
            sleep.assert_called_once_with(2)
        Failure.content = b"permission denied"
        request.execute.side_effect = [Failure()]
        with self.assertRaises(Failure):
            core._gmail_execute(request, 2)
