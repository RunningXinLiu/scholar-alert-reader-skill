from __future__ import annotations

import unittest

from scholar_alert_reader import core
from scholar_alert_reader.ranking import format as ranking_format
from scholar_alert_reader.ranking import scorer


def mk_paper(**kwargs: object) -> core.Paper:
    defaults = {
        "id": "paper-1",
        "title": "",
        "authors_source": "",
        "snippet": "",
        "url": "https://example.org/paper",
        "scholar_url": "https://scholar.google.com/paper",
        "first_seen": "2026-01-01",
        "last_seen": "2026-01-01",
        "alerts": ["demo"],
        "occurrences": 1,
    }
    defaults.update(kwargs)
    return core.Paper(**defaults)  # type: ignore[arg-type]


class RankingScoringTests(unittest.TestCase):
    def test_das_aliases_are_counted_once_at_the_strongest_profile_weight(self) -> None:
        profile = {
            "focus_terms": [{"term": "distributed acoustic sensing", "weight": 8}],
            "methods": [{"term": "DAS", "weight": 4}, {"term": "distributed acoustic sensing", "weight": 4}],
            "tier_thresholds": {"must_read": 18, "skim": 6},
        }
        for name in ("Distributed acoustic sensing", "DAS", "Distributed acoustic sensing (DAS)", "DAS-based"):
            with self.subTest(name=name):
                paper = mk_paper(title=f"{name} for pipeline leak detection", snippet="DAS arrays")
                result = scorer.score_paper(paper, profile, None)
                self.assertEqual(result.total, 16)
                self.assertEqual(paper.tier, "Skim")
                self.assertEqual(len(result.components), 1)
                self.assertEqual(result.components[0].evidence_field, "title")
                self.assertEqual(result.tags, {"focus", "method"})

    def test_english_boundaries_do_not_block_chinese_or_hyphenated_titles(self) -> None:
        profile = {"focus_terms": ["DAS", "surface wave", "面波"]}
        for title, expected in [
            ("Dastardly dashboard and pandas", []),
            ("DAS2", []),
            ("应用DAS观测面波", ["DAS", "面波"]),
            ("Rayleigh and other surface‑waves", ["surface wave"]),
        ]:
            with self.subTest(title=title):
                result = scorer.score_paper(mk_paper(title=title), profile, None)
                self.assertEqual(result.matched_terms, expected)

    def test_term_aliases_explicit_aliases_and_repeated_sections(self) -> None:
        profile = {
            "term_aliases": {"full waveform inversion": ["FWI"]},
            "focus_terms": [{"term": "full-waveform inversion", "weight": 7}],
            "semantic_queries": [{"term": "Full waveform inversion", "weight": 2}],
            "methods": ["FWI"],
        }
        paper = mk_paper(title="FWI studies", snippet="Full waveform inversion examples")
        result = scorer.score_paper(paper, profile, None)
        self.assertEqual(result.total, 14)
        self.assertEqual(result.matched_terms, ["FWI"])
        self.assertEqual(result.components[0].evidence_field, "title")
        self.assertEqual(result.total, sum(c.value for c in result.components))

    def test_alert_labels_and_author_surnames_do_not_create_topic_evidence(self) -> None:
        paper = mk_paper(title="Library management", alerts=["DAS"], authors_source="A Das, L Pang")
        profile = {"methods": ["DAS"], "watch_authors": ["L Pan"]}
        result = scorer.score_paper(paper, profile, None)
        self.assertEqual(result.total, 0)
        self.assertEqual(result.matched_terms, [])

    def test_feedback_and_exclusions_are_token_aware(self) -> None:
        profile = {"exclude_terms": ["course", "DAS"]}
        feedback = {"terms": [{"term": "DAS", "direction": "negative", "weight": 4}]}
        result = scorer.score_paper(mk_paper(title="Dashboard discourse"), profile, None, feedback)
        self.assertEqual(result.total, 0)
        result = scorer.score_paper(mk_paper(title="DAS measurements"), profile, None, feedback)
        self.assertIn("-DAS", result.matched_terms)
        self.assertIn("user:-DAS", result.matched_terms)

    def test_paper_derived_terms_never_accumulate_or_create_conflicting_feedback(self) -> None:
        paper = mk_paper(title="Animal responses to ambient acoustic noise and surface waves")
        terms = [
            {"term": word, "direction": "positive", "weight": 4, "sources": ["paper"],
             "source_paper_ids": ["one", "two"]}
            for word in ("noise", "surface", "wave", "ambient", "acoustic", "ambient acoustic noise")
        ]
        terms.append({"term": "noise", "direction": "negative", "weight": 2, "sources": ["paper"]})
        feedback = {"terms": terms}
        before = repr(feedback)
        result = scorer.score_paper(paper, {}, None, feedback)
        self.assertEqual(result.total, 0)
        self.assertEqual(result.matched_terms, [])
        self.assertNotIn("feedback", result.tags)
        self.assertEqual(repr(feedback), before)

    def test_paper_feedback_still_has_a_single_bounded_affinity_signal(self) -> None:
        paper = mk_paper(id="other", title="Crustal imaging with seismic ambient noise tomography")
        seed = mk_paper(id="seed", title=paper.title)
        feedback = {
            "papers": {"seed": {"status": "interested"}},
            "terms": [{"term": word, "weight": 4, "sources": ["paper"]} for word in paper.title.split()],
        }
        result = scorer.score_paper(paper, {}, None, feedback, [seed])
        self.assertEqual(result.total, 6)
        self.assertEqual(result.matched_terms, [f"similar:{seed.title}"])
        self.assertEqual(result.tags, {"adaptive"})

    def test_manual_terms_keep_weights_and_override_paper_derived_aliases(self) -> None:
        paper = mk_paper(title="Full waveform inversion (FWI) for surface imaging")
        profile = {"term_aliases": {"full waveform inversion": ["FWI"]}}
        feedback = {"terms": [
            {"term": "full waveform inversion", "weight": 99, "direction": "negative", "sources": ["paper"]},
            {"term": "FWI", "weight": 5, "direction": "positive", "sources": ["manual"]},
            {"term": "Full-waveform inversion", "weight": 3, "direction": "positive", "sources": ["paper", "manual"]},
            {"term": "imaging", "weight": 2, "direction": "negative", "sources": ["paper", "manual"]},
            {"term": "surface", "weight": 1, "direction": "positive"},
        ]}
        result = scorer.score_paper(paper, profile, None, feedback)
        self.assertEqual(result.total, 5 - 2 + 1)
        self.assertEqual(set(result.matched_terms), {"user:full waveform inversion", "user:-imaging", "user:surface"})

    def test_machine_priority_reading_progress_and_deferral_are_not_training_labels(self) -> None:
        profile = {"adaptive_ranking": {"enabled": True, "seed_tiers": ["Must read"]}}
        seed = mk_paper(id="seed", title="Sparse ambient noise tomography", tier="Must read")
        target = mk_paper(id="target", title=seed.title)
        for record in (None, {}, {"reading_status": "read"}, {"reading_status": "reading"},
                       {"status": "neutral", "defer_until": "2099-03-02", "project": "noise"}):
            with self.subTest(record=record):
                feedback = {"papers": {"seed": record}} if record is not None else None
                result = scorer.score_paper(target, profile, None, feedback, [seed])
                self.assertEqual(result.total, 0)
                self.assertNotIn("adaptive", result.tags)
        feedback = {"papers": {"seed": {"reading_status": "read", "signals": {"more_like_this": True}}}}
        self.assertGreater(scorer.score_paper(target, profile, None, feedback, [seed]).total, 0)

    def test_feedback_similarity_ignores_auto_tags_alerts_and_prior_scores(self) -> None:
        shared = {"alerts": ["sparse ambient noise tomography"], "tags": ["waveform", "modeling"],
                  "matched_terms": ["earthquake detection"]}
        seed = mk_paper(id="seed", title="Offshore arrays", **shared)
        target = mk_paper(id="other", title="Hydraulic methods", **shared)
        feedback = {"papers": {"seed": {"status": "interested"}}}
        self.assertEqual(scorer.score_paper(target, {}, None, feedback, [seed]).total, 0)

    def test_archive_is_local_until_user_requests_fewer_similar_papers(self) -> None:
        seed = mk_paper(id="seed", title="Seismic monitoring with dense arrays")
        target = mk_paper(id="other", title=seed.title)
        feedback = {"papers": {"seed": {"status": "archive"}}}
        self.assertEqual(scorer.score_paper(seed, {}, None, feedback, [seed]).forced_tier, "Archive")
        self.assertEqual(scorer.score_paper(target, {}, None, feedback, [seed]).total, 0)
        feedback["papers"]["seed"]["signals"] = {"less_like_this": True}
        self.assertLess(scorer.score_paper(target, {}, None, feedback, [seed]).total, 0)
        seed.title = "Wholly unrelated topic"
        self.assertEqual(scorer.score_paper(target, {}, None, feedback, [seed]).total, 0)

    def test_score_breakdown_matches_legacy_score(self) -> None:
        paper = mk_paper(
            id="p1",
            title="Ambient noise tomography for Taiwan crust",
            authors_source="A Researcher",
            snippet="We test ambient noise and surface-wave tomography.",
            occurrences=2,
        )
        profile = {
            "focus_terms": [{"term": "ambient noise", "weight": 4}],
            "methods": [{"term": "tomography", "weight": 3}],
            "regions": [{"term": "Taiwan", "weight": 2}],
            "watch_authors": [{"term": "A Researcher", "weight": 5}],
            "tier_thresholds": {"must_read": 8, "skim": 3},
        }

        result = scorer.score_paper(paper, profile, None, None, [])

        self.assertEqual(result.total, paper.score)
        self.assertEqual(result.total, paper.score)
        self.assertIn("topical_relevance", {c.name for c in result.components})
        self.assertIn("method_relevance", {c.name for c in result.components})
        self.assertIn("authority_signal", {c.name for c in result.components})
        self.assertIn("novelty_signal", {c.name for c in result.components})
        self.assertAlmostEqual(result.total, sum(c.value for c in result.components), places=6)

    def test_focus_terms_map_to_topical_relevance(self) -> None:
        paper = mk_paper(id="f1", title="Surface-wave anisotropy in brittle crust", snippet="")
        profile = {"focus_terms": [{"term": "anisotropy", "weight": 4}], "tier_thresholds": {"must_read": 8, "skim": 3}}
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("topical_relevance", [c.name for c in result.components])
        self.assertTrue(any(c.name == "topical_relevance" and c.value > 0 for c in result.components))

    def test_scoring_reasons_follow_profile_language(self) -> None:
        english_paper = mk_paper(id="lang-en", title="Ambient noise tomography", snippet="")
        english = {"language": "en", "focus_terms": [{"term": "ambient noise", "weight": 4}], "tier_thresholds": {"must_read": 8, "skim": 3}}
        scorer.score_paper(english_paper, english, None, None, [])
        self.assertTrue(any("Title matched" in reason for reason in english_paper.reasons))
        self.assertFalse(any("标题命中" in reason for reason in english_paper.reasons))

        chinese_paper = mk_paper(id="lang-zh", title="Ambient noise tomography", snippet="")
        chinese = {"language": "zh-CN", "focus_terms": [{"term": "ambient noise", "weight": 4}], "tier_thresholds": {"must_read": 8, "skim": 3}}
        scorer.score_paper(chinese_paper, chinese, None, None, [])
        self.assertTrue(any("标题命中" in reason for reason in chinese_paper.reasons))

    def test_methods_map_to_method_relevance(self) -> None:
        paper = mk_paper(id="m1", title="An AI phase picking model for earthquakes", snippet="")
        profile = {"methods": [{"term": "phase picking", "weight": 3}], "tier_thresholds": {"must_read": 8, "skim": 3}}
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("method_relevance", [c.name for c in result.components])
        self.assertTrue(any(c.name == "method_relevance" and c.value > 0 for c in result.components))

    def test_regions_map_to_domain_relevance(self) -> None:
        paper = mk_paper(id="r1", title="Microseismic survey in Taiwan", snippet="")
        profile = {"regions": [{"term": "Taiwan", "weight": 2}], "tier_thresholds": {"must_read": 8, "skim": 3}}
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("domain_relevance", [c.name for c in result.components])
        self.assertTrue(any(c.name == "domain_relevance" and c.value > 0 for c in result.components))

    def test_semantic_queries_map_to_semantic_similarity(self) -> None:
        paper = mk_paper(id="s1", title="Neural operator for earthquake source inversion", snippet="new framework for crustal imaging")
        profile = {
            "semantic_queries": [{"term": "seismic source inversion", "weight": 5}],
            "tier_thresholds": {"must_read": 8, "skim": 3},
        }
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("semantic_similarity", [c.name for c in result.components])
        self.assertTrue(any(c.name == "semantic_similarity" and c.value > 0 for c in result.components))

    def test_watch_authors_map_to_authority_signal(self) -> None:
        paper = mk_paper(id="a1", title="General geophysical method", authors_source="Famous Author - Journal - 2026")
        profile = {
            "watch_authors": [{"term": "famous author", "weight": 4}],
            "tier_thresholds": {"must_read": 8, "skim": 3},
        }
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("authority_signal", [c.name for c in result.components])

    def test_exclude_terms_apply_penalty_component(self) -> None:
        paper = mk_paper(id="x1", title="A benchmark paper on reservoir data", snippet="")
        profile = {
            "focus_terms": [{"term": "reservoir", "weight": 5}],
            "exclude_terms": [{"term": "benchmark", "weight": 2}],
            "tier_thresholds": {"must_read": 8, "skim": 3},
        }
        result = scorer.score_paper(paper, profile, None, None, [])
        self.assertIn("exclusion_penalty", [c.name for c in result.components])
        self.assertLess(sum(c.value for c in result.components if c.name == "exclusion_penalty"), 0)

    def test_feedback_interested_retains_as_skim_without_priority_override(self) -> None:
        paper = mk_paper(id="f2", title="Sparse monitoring of crust", snippet="")
        feedback = {"papers": {"f2": {"status": "interested"}}, "terms": [], "version": 1}
        result = scorer.score_paper(paper, {}, None, feedback, [])
        self.assertEqual(paper.tier, "Skim")
        self.assertIn("feedback_similarity", [c.name for c in result.components])

    def test_priority_override_forces_must_read(self) -> None:
        paper = mk_paper(id="f2b", title="Sparse monitoring of crust", snippet="")
        feedback = {"papers": {"f2b": {"status": "interested", "priority_override": "must_read"}}, "terms": [], "version": 1}
        result = scorer.score_paper(paper, {}, None, feedback, [])
        self.assertEqual(paper.tier, "Must read")
        self.assertIn("feedback_similarity", [c.name for c in result.components])

    def test_feedback_archive_forces_archive(self) -> None:
        paper = mk_paper(id="f3", title="Interesting paper", snippet="")
        feedback = {"papers": {"f3": {"status": "archive"}}, "terms": [], "version": 1}
        result = scorer.score_paper(paper, {"focus_terms": [{"term": "paper", "weight": 99}], "tier_thresholds": {"must_read": 8, "skim": 3}}, None, feedback, [])
        self.assertEqual(paper.tier, "Archive")
        self.assertIn("feedback_similarity", [c.name for c in result.components])

    def test_more_like_this_and_less_like_this_feedback_signals(self) -> None:
        paper = mk_paper(id="f4", title="Robust ambient noise workflow", snippet="")
        feedback = {
            "papers": {
                "f4": {
                    "status": "interested",
                    "signals": {"more_like_this": True, "less_like_this": False},
                }
            },
            "terms": [],
            "version": 1,
        }
        result = scorer.score_paper(paper, {}, None, feedback, [])
        self.assertEqual(paper.tier, "Skim")
        component_names = {c.name for c in result.components}
        self.assertIn("feedback_similarity", component_names)
        self.assertTrue(
            any(c.name == "feedback_similarity" and c.value > 0 for c in result.components),
            "positive feedback signal should be reflected in feedback_similarity",
        )

    def test_adaptive_positive_and_negative_seed_scores_affect_feedback_similarity(self) -> None:
        profile = {"adaptive_ranking": {"enabled": True, "positive_weight": 5, "negative_weight": 5, "min_overlap": 2, "max_seed_papers": 5}}
        seed_positive = mk_paper(
            id="seed-p",
            title="Sparse ambient noise tomography",
            snippet="surface-wave tomography ambient noise",
            authors_source="Expert A",
        )
        seed_negative = mk_paper(
            id="seed-n",
            title="Synthetic benchmark dataset",
            snippet="machine learning benchmark",
            authors_source="Expert B",
        )
        target = mk_paper(id="target", title="Ambient noise tomography of crustal structure", snippet="surface wave inversion")
        feedback = {
            "papers": {
                "seed-p": {"status": "interested"},
                "seed-n": {"status": "archive", "signals": {"less_like_this": True}},
            },
            "version": 1,
            "terms": [],
        }

        result = scorer.score_paper(target, profile, None, feedback, [seed_positive, seed_negative])
        self.assertIn("feedback_similarity", [c.name for c in result.components])
        self.assertAlmostEqual(
            result.total,
            sum(c.value for c in result.components),
            places=6,
        )

        feedback_delta = sum(c.value for c in result.components if c.name == "feedback_similarity")
        self.assertNotEqual(feedback_delta, 0.0)

    def test_exclude_term_creates_penalty(self) -> None:
        paper = mk_paper(
            id="p2",
            title="A dataset paper on microseism",
            snippet="This dataset includes many test cases.",
            occurrences=1,
            authors_source="",
        )
        profile = {
            "focus_terms": [{"term": "fault", "weight": 2}],
            "exclude_terms": [{"term": "dataset", "weight": 3}],
            "tier_thresholds": {"must_read": 8, "skim": 3},
        }

        result = scorer.score_paper(paper, profile, None, None, [])

        self.assertLess(sum(c.value for c in result.components if c.name == "exclusion_penalty"), 0)
        self.assertLessEqual(paper.score, 0)
        self.assertEqual(paper.tier, "Archive")

    def test_runtime_boost_is_applied_as_topical_relevance(self) -> None:
        paper = mk_paper(id="p3", title="Phase picking for induced seismicity")
        result = scorer.score_paper(paper, {}, "phase picking", None, [])

        self.assertEqual(result.total, paper.score)
        self.assertIn("topical_relevance", {c.name for c in result.components})
        self.assertGreater(paper.score, 0)
        self.assertEqual(paper.tier, "Must read")

    def test_feedback_and_adaptive_signals_are_reflected_in_score(self) -> None:
        paper = mk_paper(id="p4", title="Ambient noise for crustal model")
        profile = {"language": "zh-CN", "adaptive_ranking": {"enabled": True, "min_overlap": 2, "positive_weight": 4, "negative_weight": 5}}
        feedback = {
            "version": 1,
            "updated_at": "2026-01-01T00:00:00",
            "papers": {
                "p4": {"status": "interested", "priority_override": "must_read"},
                "seed": {
                    "status": "interested",
                    "title": "Ambient noise deep array",
                    "note": "good signal example",
                },
            },
            "terms": [],
        }
        seed = mk_paper(
            id="seed",
            title="Ambient noise deep array",
            snippet="dense array",
            authors_source="B Researcher",
            alerts=["seed"],
            tier="Must read",
        )

        result = scorer.score_paper(paper, profile, None, feedback, [seed])

        self.assertEqual(result.total, paper.score)
        self.assertEqual(paper.tier, "Must read")
        self.assertIn("feedback_similarity", {c.name for c in result.components})
        self.assertTrue(any("反馈相似度加权" in reason for reason in result.reasons))

    def test_human_score_component_lines_are_readable_and_show_penalties(self) -> None:
        paper = mk_paper(id="hr1", title="Readable score output")
        paper.score_components = [
            {
                "name": "topical_relevance",
                "value": 5.0,
                "matched_terms": ["ambient noise"],
                "explanation": "Title matched topical query.",
                "evidence_field": "title",
            },
            {
                "name": "exclusion_penalty",
                "value": -2.0,
                "matched_terms": ["benchmark"],
                "explanation": "Excluded benchmark-like wording.",
                "evidence_field": "snippet",
            },
        ]

        lines = ranking_format.human_score_component_lines(paper, include_zero=True)

        topic_line = next((line for line in lines if "Topic fit" in line), "")
        penalty_line = next((line for line in lines if "Exclusion penalty" in line), "")
        self.assertTrue(topic_line, "Expected topical component line in readable output.")
        self.assertTrue(penalty_line, "Expected exclusion component line in readable output.")
        self.assertIn("Topic fit", topic_line)
        self.assertNotIn("topical_relevance", topic_line)
        self.assertIn("ambient noise", topic_line)
        self.assertRegex(topic_line, r"\+\d")
        self.assertIn("Exclusion penalty", penalty_line)
        self.assertNotIn("exclusion_penalty", penalty_line)
        self.assertIn("penalty", penalty_line.lower())
        self.assertIn("benchmark", penalty_line)
        self.assertRegex(penalty_line, r"-\d")


if __name__ == "__main__":
    unittest.main()
