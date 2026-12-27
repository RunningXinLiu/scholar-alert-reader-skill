from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from scholar_alert_reader.literature_context import LiteratureContext, aggregate_history, compare_history


class LiteratureContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_match_three_sources_and_use_only_template_metadata(self):
        bib = self.root / "library.bib"
        bib.write_text("@article{a,title={Paper in press},doi={10.1016/EX.A}}", encoding="utf-8")
        lib = self.root / "library.json"
        lib.write_text(json.dumps([{"title": "Time-Lapse DAS monitoring"}]), encoding="utf-8")
        notes = self.root / "notes"
        notes.mkdir()
        note = notes / "review.md"
        note.write_text("---\nnode_type: paper_note\npaper_ids:\n  - 'id-x'\n---\n\n# 监测论文\n\nSecret data", encoding="utf-8")
        (notes / "README.md").write_text("---\ntitle: Another title\n---\n", encoding="utf-8")
        (notes / "ignored.md").write_text("---\nnode_type: synthesis\ntitle: Another title\n---\n", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        context = LiteratureContext.load(lib, bib, notes)
        result = context.lookup({"id": "id-x", "title": "Time lapse DAS monitoring!",
                                 "metadata": {"crossref": {"doi": "https://doi.org/10.1016/ex.a"}}})
        self.assertEqual(result["known_basis"], {"Zotero": "DOI", "Scholar": "规范化标题", "Obsidian": "笔记记录的论文 ID"})
        self.assertEqual(context.lookup({"title": "监测论文"})["known_in"], ["Obsidian"])
        self.assertEqual(context.lookup({"title": "Another title"})["known_in"], [])
        self.assertEqual(result["related"], [])
        self.assertNotIn("Secret data", str(result))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()})

    def test_conflicting_doi_is_never_an_exact_match(self):
        data = self.root / "zotero.json"
        data.write_text(json.dumps({"items": [{"title": "地震面波反演", "DOI": "10.1234/example"}]}), encoding="utf-8")
        context = LiteratureContext.load(zotero_path=data)
        self.assertEqual(context.lookup({"title": "地震面波反演", "url": "https://doi.org/10.1234/example?utm=x"})["known_in"], ["Zotero"])
        result = context.lookup({"title": "地震面波反演", "doi": "10.1234/unrelated"})
        self.assertEqual(result["known_in"], [])
        self.assertIn("冲突", result["warnings"][0])
        self.assertEqual(result["related"], [])

    def test_title_without_doi_does_not_select_between_ambiguous_matches(self):
        data = self.root / "zotero.json"
        data.write_text(json.dumps([{"title": "Title", "DOI": "10.1234/a"}, {"title": "Title", "DOI": "10.1234/b"}]))
        ctx = LiteratureContext.load(zotero_path=data)
        result = ctx.lookup({"title": "Title"})
        self.assertEqual(result["known_in"], [])
        self.assertIn("多个 DOI", result["warnings"][0])
        self.assertEqual(ctx.lookup({"title": "Title", "doi": "10.1234/a"})["known_in"], ["Zotero"])

    def test_exclude_freshly_retained_and_deduplicate_neighbors(self):
        lib = self.root / "retained.json"
        first = {"id": "old", "title": "Rayleigh wave dispersion in Japan", "doi": "10.1111/ab"}
        new = {"id": "new", "title": "Rayleigh wave dispersion measurements"}
        records = [first, new, {"title": "Rayleigh wave dispersion in China", "doi": "10.1111/ab"},
                   {"title": "Unrelated data in Japan"}]
        lib.write_text(json.dumps(records))
        context = LiteratureContext.load(library_path=lib, exclude_ids={"new"})
        result = context.lookup(new)
        self.assertFalse(result["known_in"])
        self.assertEqual(len(result["related"]), 1)
        self.assertIn("rayleigh", result["related"][0]["basis"])
        self.assertEqual(result["related"][0]["source"], "Scholar")
        self.assertEqual(context.lookup(new, limit=0)["related"], [])
        self.assertFalse(context.lookup({**first, "is_new": True})["known_in"])

    def test_bad_sources_do_not_abort_or_leak_file_paths(self):
        invalid = self.root / "private.json"
        invalid.write_text("bad json")
        ctx = LiteratureContext.load(invalid, self.root / "missing.bib", self.root / "missing")
        result = ctx.lookup({"title": "test"})
        self.assertEqual(len(result["warnings"]), 3)
        self.assertNotIn(str(self.root), str(result))


class HistoryTests(unittest.TestCase):
    def setUp(self):
        paper = {"title": "A paper", "topics": ["波场", "波场"], "doi": "10.1234/a"}
        self.old = {"complete": True, "window_start": "2026-01-01T00:00:00Z",
                    "window_end": "2026-01-15T00:00:00Z", "history_profile": "v1",
                    "history": [paper, {**paper, "title": "Updated title"}, {"title": "A-paper", "topics": ["波场"]}]}
        self.current = {**self.old, "window_start": "2026-01-15T08:00:00+08:00",
                        "window_end": "2026-01-29T08:00:00+08:00",
                        "history": [paper, {**paper, "doi": "10.1234/b", "topics": []}]}

    def test_equal_disjoint_window_and_doi_first_dedup(self):
        items = compare_history(self.current, [self.old, self.current])
        self.assertIn("1/1 → 1/2（-50.0 个百分点）", items[1])
        self.assertIn("待核实", items[-1])
        self.assertIn("订阅", items[0])

    def test_invalid_or_incomparable_baselines_skipped(self):
        overlap = {**self.old, "window_start": "2026-01-08T00:00:00Z", "window_end": "2026-01-22T00:00:00Z"}
        items = compare_history(self.current, [
            overlap, {**self.old, "window_end": "2026-01-12T00:00:00Z"},
            {**self.old, "complete": False}, {**self.old, "history_profile": "v2"},
            {**self.old, "window_start": "2026-01-01"}, {**self.old, "history": [{"title": "missing topics"}]},
        ])
        self.assertIn("暂缺", items[0])
        self.assertIn("未作", compare_history({**self.current, "complete": False}, [self.old])[0])

    def test_zero_count_is_not_a_trend(self):
        self.assertIn("暂不比较", compare_history(self.current, [{**self.old, "history": []}])[0])

    def test_monthly_union_cross_topic_and_doi_first(self):
        self.current["history"][1].update(title="Second paper", topics=["波场", "不确定性"])
        report = aggregate_history(self.current, [self.current, self.old])
        self.assertIn("连续 28 天", report[0])
        self.assertIn("合并去重后共 2 篇", report[0])
        self.assertIn("波场 2 篇", report[1])
        self.assertIn("1 篇同时命中", report[2])

    def test_monthly_no_doi_does_not_bridge_conflicting_same_title_dois(self):
        report = aggregate_history(self.current, [self.old])
        self.assertIn("合并去重后共 3 篇", report[0])

    def test_scheduler_drift_is_not_a_full_month(self):
        overlap = {**self.old, "window_start": "2026-01-01T00:03:10Z", "window_end": "2026-01-15T00:03:10Z"}
        gap = {**self.old, "window_start": "2025-12-31T23:59:00Z", "window_end": "2026-01-14T23:59:00Z"}
        overlap_note = aggregate_history(self.current, [overlap])[0]
        self.assertIn("重叠 0:03:10", overlap_note)
        self.assertIn("实际覆盖 27 天 23:56:50", overlap_note)
        self.assertIn("不作完整 28 天", overlap_note)
        gap_note = aggregate_history(self.current, [overlap, gap])[0]
        self.assertIn("空档 0:01:00", gap_note)
        self.assertIn("不作完整 28 天", gap_note)

    def test_incompatible_monthly_history_skipped(self):
        invalid = [
            {**self.old, "window_start": "2025-12-31T00:00:00Z", "window_end": "2026-01-14T00:00:00Z"},
            {**self.old, "window_end": "2026-01-14T23:00:00Z"},
            {**self.old, "complete": False}, {**self.old, "history_profile": "v2"},
            self.current,
        ]
        self.assertIn("未作月度汇总", aggregate_history(self.current, invalid)[0])
        self.assertIn("未作月度汇总", aggregate_history({**self.current, "complete": False}, [self.old])[0])


if __name__ == "__main__":
    unittest.main()
