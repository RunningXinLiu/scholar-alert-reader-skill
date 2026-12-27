"""Explainable paper scoring with one profile weight per research concept."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
import re
from typing import Any

from ..models import ScoreComponent


TITLE_STOPWORDS = {
    "about",
    "across",
    "after",
    "among",
    "and",
    "analysis",
    "are",
    "based",
    "before",
    "between",
    "can",
    "case",
    "could",
    "data",
    "during",
    "earth",
    "effects",
    "evidence",
    "for",
    "from",
    "global",
    "had",
    "has",
    "have",
    "her",
    "high",
    "his",
    "implications",
    "into",
    "its",
    "large",
    "may",
    "might",
    "model",
    "models",
    "new",
    "not",
    "onto",
    "our",
    "over",
    "paper",
    "per",
    "regional",
    "results",
    "shall",
    "should",
    "study",
    "system",
    "that",
    "the",
    "their",
    "this",
    "through",
    "toward",
    "towards",
    "under",
    "using",
    "via",
    "was",
    "were",
    "where",
    "which",
    "while",
    "will",
    "with",
    "within",
    "without",
    "would",
    "your",
}


@dataclass
class ScoreComputation:
    """Structured output for one paper scoring run."""

    total: int
    matched_terms: list[str] = field(default_factory=list)
    tags: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)
    forced_tier: str | None = None
    components: list[ScoreComponent] = field(default_factory=list)


ScoreBreakdown = ScoreComputation


@dataclass
class _TermHit:
    term: str
    weight: int
    section: str
    field: str
    tags: list[str] = field(default_factory=list)
    overlap: list[str] = field(default_factory=list)


@dataclass
class _SeedPaper:
    """Lean fallback paper-like object used for adaptive scoring."""

    id: str
    title: str
    authors_source: str = ""
    snippet: str = ""
    alerts: list[str] = field(default_factory=list)
    url: str = ""
    scholar_url: str = ""
    matched_terms: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    tier: str = "Skim"
    occurrences: int = 1
    first_seen: str = ""
    last_seen: str = ""


def profile_language(profile: dict[str, Any] | None) -> str:
    raw = str((profile or {}).get("language", "") or "").strip().lower()
    return "zh" if raw.startswith("zh") else "en"


def _msg(lang: str, zh: str, en: str) -> str:
    return zh if lang == "zh" else en


def _text_fields(paper: Any) -> dict[str, str]:
    return {
        "title": str(getattr(paper, "title", "")).lower(),
        "authors_source": str(getattr(paper, "authors_source", "")).lower(),
        "snippet": str(getattr(paper, "snippet", "")).lower(),
        "alerts": " ".join(getattr(paper, "alerts", [])).lower(),
    }


def _term_key(term: str) -> str:
    return re.sub(r"[\s_\-‐‑‒–—]+", " ", term.casefold()).strip()


@lru_cache(maxsize=2048)
def _term_pattern(key: str, allow_plural: bool) -> re.Pattern[str]:
    # ASCII boundaries also allow DAS in Chinese text such as 基于DAS的监测.
    left = r"(?<![a-z0-9])" if re.match("[a-z0-9]", key) else ""
    right = r"(?![a-z0-9])" if re.search("[a-z0-9]$", key) else ""
    # Preserve common singular/plural matches, without turning DAS into DASS.
    plural = "s?" if allow_plural and not key.endswith("s") and re.search(r"(?:^| )[a-z]{4,}$", key) else ""
    phrase = r"[\s_\-‐‑‒–—]+".join(re.escape(word) for word in key.split())
    return re.compile(left + phrase + plural + right, re.I)


def _matches(term: str, text: str, *, allow_plural: bool = True) -> bool:
    key = _term_key(term)
    return bool(key and _term_pattern(key, allow_plural).search(text))


def _concept_terms(items: list[dict[str, Any]], profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Collapse duplicate weights, keeping the spellings used for evidence."""
    spellings = {_term_key(i["term"]): i["term"] for i in items}
    aliases = profile.get("term_aliases", {})
    aliases = dict(aliases) if isinstance(aliases, dict) else {}
    # Existing seismology profiles already list both forms. Avoid expanding
    # an ambiguous acronym in other projects unless explicitly configured.
    if "distributed acoustic sensing" in spellings and "das" in spellings:
        aliases.setdefault("distributed acoustic sensing", ["DAS"])
    by_key: dict[str, tuple[str, ...]] = {}
    for full, forms in aliases.items():
        if not isinstance(full, str) or not isinstance(forms, list):
            continue
        names = tuple(name.strip() for name in [full, *forms] if isinstance(name, str) and _term_key(name))
        for name in names:
            by_key[_term_key(name)] = names
    selected: dict[str, dict[str, Any]] = {}
    for item in items:
        key = _term_key(item["term"])
        variants = by_key.get(key, (item["term"],))
        concept = _term_key(variants[0])
        current = selected.get(concept)
        strongest = current if current and current["weight"] >= item["weight"] else item
        tags = set(item.get("tags", [])) | set((current or {}).get("tags", []))
        selected[concept] = {**strongest, "variants": variants, "tags": sorted(tags)}
    return list(selected.values())


def _coerce_terms(items: Any, section: str, default_weight: int = 1) -> list[dict[str, Any]]:
    terms: list[dict[str, Any]] = []
    fallback_tags = {
        "focus_terms": ["focus"],
        "regions": ["region"],
        "methods": ["method"],
        "semantic_queries": ["semantic"],
        "watch_authors": ["watchlist"],
        "runtime_boost": ["boost"],
    }
    for item in items or []:
        if isinstance(item, str):
            term = item.strip()
            if term:
                terms.append(
                    {
                        "term": term,
                        "weight": default_weight,
                        "section": section,
                        "tags": fallback_tags.get(section, []),
                    }
                )
        elif isinstance(item, dict):
            term = str(item.get("term", "")).strip()
            if term:
                tags = [str(tag) for tag in item.get("tags", [])]
                if not tags:
                    tags = fallback_tags.get(section, [])
                terms.append(
                    {
                        "term": term,
                        "weight": int(item.get("weight", default_weight)),
                        "section": section,
                        "tags": tags,
                    }
                )
    return terms


def split_csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def profile_terms(profile: dict[str, Any], boost: str | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build positive/negative term banks from profile + boost string."""

    positive: list[dict[str, Any]] = []
    negative: list[dict[str, Any]] = []
    for section, default_weight in [
        ("focus_terms", 2),
        ("regions", 2),
        ("methods", 2),
        ("semantic_queries", 3),
        ("watch_authors", 2),
    ]:
        positive.extend(_coerce_terms(profile.get(section, []), section, default_weight))
    negative.extend(_coerce_terms(profile.get("exclude_terms", []), "exclude_terms", 3))

    for term in split_csv(boost):
        positive.append({"term": term, "weight": 6, "section": "runtime_boost", "tags": ["boost"]})
    return positive, negative


def _semantic_token(value: str) -> str:
    token = value.lower().strip("-_")
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 4 and token.endswith(("ing", "ers")):
        return token[:-3]
    if len(token) > 3 and token.endswith(("ed", "es")):
        return token[:-2]
    if len(token) > 3 and token.endswith("s"):
        return token[:-1]
    return token


def _semantic_tokens(value: str) -> set[str]:
    found = re.findall(r"[a-z0-9]+", value.lower())
    tokens = {_semantic_token(token) for token in found}
    return {token for token in tokens if token and token not in TITLE_STOPWORDS and len(token) > 2}


@lru_cache(maxsize=128)
def _affinity_tokens(text: str) -> frozenset[str]:
    """Reuse only immutable content tokens, never a paper's feedback or score."""
    return frozenset(_semantic_tokens(text))


def _paper_affinity_tokens(paper: Any) -> frozenset[str]:
    # Generated tags, alert names and earlier rankings are not paper content.
    return _affinity_tokens(f"{getattr(paper, 'title', '')} {getattr(paper, 'snippet', '')}")


def _semantic_term_hit(item: dict[str, Any], fields: dict[str, str]) -> tuple[int, str, list[str]] | None:
    term_tokens = _semantic_tokens(str(item.get("term", "")))
    if len(term_tokens) < 2:
        return None
    field_tokens = {field_name: _semantic_tokens(field_text) for field_name, field_text in fields.items()}
    haystack_tokens = set().union(*field_tokens.values()) if field_tokens else set()
    overlap = sorted(term_tokens & haystack_tokens)
    required = max(2, (len(term_tokens) * 3 + 4) // 5)
    if len(overlap) < required:
        return None
    ratio = len(overlap) / len(term_tokens)
    base_weight = int(item.get("weight", 1))
    weight = max(1, round(base_weight * ratio))
    if field_tokens.get("title", set()) & set(overlap):
        weight += 1
        field_name = "semantic:title"
    else:
        field_name = "semantic"
    return weight, field_name, overlap[:8]


def _component_name(section: str) -> str:
    return {
        "focus_terms": "topical_relevance",
        "regions": "domain_relevance",
        "methods": "method_relevance",
        "watch_authors": "authority_signal",
        "semantic_queries": "semantic_similarity",
        "runtime_boost": "topical_relevance",
        "exclude_terms": "exclusion_penalty",
    }.get(section, section)


def _record_hit(
    components: list[ScoreComponent],
    section: str,
    delta: float,
    field: str,
    matched_term: str,
    explanation: str,
    evidence_field: str,
) -> None:
    if delta == 0:
        return
    components.append(
        ScoreComponent(
            name=_component_name(section),
            value=float(delta),
            matched_terms=[matched_term],
            explanation=explanation,
            evidence_field=evidence_field,
        )
    )


def _explicit_feedback_terms(feedback: dict[str, Any], profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Skip auto-extracted keywords; the originating paper already informs affinity."""
    explicit = []
    for item in feedback.get("terms", []):
        if not isinstance(item, dict):
            continue
        sources = item.get("sources")
        if sources == "paper" or (isinstance(sources, list) and sources and all(s == "paper" for s in sources)):
            continue
        term = str(item.get("term", "")).strip()
        if term:
            # Mixed and legacy records may contain an explicit user weight.
            explicit.append({**item, "term": term, "weight": int(item.get("weight", 3))})
    # Same rule as the profile: one strongest weight per concept. Prefer a
    # newer explicit instruction when conflicting directions carry equal weight.
    explicit.sort(key=lambda item: str(item.get("updated_at", "")), reverse=True)
    return _concept_terms(explicit, profile)


def feedback_adjustment(
    paper: Any,
    feedback: dict[str, Any] | None,
    lang: str = "en",
    profile: dict[str, Any] | None = None,
) -> tuple[int, list[str], set[str], list[str], str | None]:
    """Apply direct feedback overrides and term-weight signals."""

    if not feedback:
        return 0, [], set(), [], None

    delta = 0
    matched_terms: list[str] = []
    tags: set[str] = set()
    reasons: list[str] = []
    forced_tier: str | None = None
    fields = _text_fields(paper)

    paper_feedback = feedback.get("papers", {}).get(str(getattr(paper, "id", "")))
    if isinstance(paper_feedback, dict):
        status = paper_feedback.get("status")
        if status == "interested":
            delta += 6
            forced_tier = "Skim"
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：这篇已标为 interested，至少进入保留阅读队列。", "User feedback: marked interested, so it stays in the retained reading queue."))
        elif status == "archive":
            delta -= 100
            forced_tier = "Archive"
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：这篇已标为 archive，强制归档。", "User feedback: marked archive, so it is forced into Archive."))

        priority_override = str(paper_feedback.get("priority_override", "") or "").strip().lower().replace("-", "_")
        if priority_override == "must_read" and status != "archive":
            delta += 12
            forced_tier = "Must read"
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：priority override = Must read，强制进入重点阅读。", "User feedback: priority override = Must read."))
        elif priority_override == "skim" and status != "archive":
            delta += 6
            forced_tier = "Skim"
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：priority override = Skim，强制进入略读队列。", "User feedback: priority override = Skim."))
        elif priority_override == "archive":
            delta -= 100
            forced_tier = "Archive"
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：priority override = Archive，强制归档。", "User feedback: priority override = Archive."))

        signals = paper_feedback.get("signals", {})
        if isinstance(signals, dict) and signals.get("more_like_this"):
            delta += 4
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：这篇曾被标记为 more-like-this。", "User feedback: marked more-like-this."))
        if isinstance(signals, dict) and signals.get("less_like_this"):
            delta -= 8
            tags.add("feedback")
            reasons.append(_msg(lang, "用户反馈：这篇曾被标记为 less-like-this。", "User feedback: marked less-like-this."))

    for item in _explicit_feedback_terms(feedback, profile or {}):
        term = next((v for v in item["variants"] if _matches(v, fields["title"]) or _matches(v, fields["snippet"])), None)
        if not term:
            continue
        weight = item["weight"]
        direction = str(item.get("direction", "positive"))
        tags.add("feedback")
        if direction == "negative":
            delta -= weight
            matched_terms.append(f"user:-{term}")
            reasons.append(_msg(lang, f"用户反馈降权：命中 `{term}`。", f"User feedback penalty: matched `{term}`."))
        else:
            delta += weight
            matched_terms.append(f"user:{term}")
            reasons.append(_msg(lang, f"用户反馈加权：命中 `{term}`。", f"User feedback boost: matched `{term}`."))

    return delta, matched_terms, tags, reasons[:5], forced_tier


def adaptive_ranking_settings(profile: dict[str, Any]) -> dict[str, Any]:
    configured = profile.get("adaptive_ranking", {})
    if not isinstance(configured, dict):
        configured = {}
    return {
        "enabled": bool(configured.get("enabled", True)),
        "positive_weight": int(configured.get("positive_weight", 4)),
        "negative_weight": int(configured.get("negative_weight", 5)),
        "min_overlap": max(2, int(configured.get("min_overlap", 3))),
        "max_seed_papers": max(1, int(configured.get("max_seed_papers", 40))),
        # Retain the legacy key for readers of this settings object. Machine
        # tiers never constitute positive user feedback.
        "seed_tiers": [],
    }


def _feedback_record_to_seed(seed_id: str, record: dict[str, Any]) -> _SeedPaper:
    return _SeedPaper(
        id=str(seed_id),
        title=str(record.get("title", "") or seed_id),
        snippet=str(record.get("snippet", "") or ""),
        url=str(record.get("url", "") or ""),
    )


def _is_positive_seed(record: dict[str, Any]) -> bool:
    signals = record.get("signals", {}) if isinstance(record.get("signals", {}), dict) else {}
    if signals.get("more_like_this"):
        return True
    if record.get("status") == "archive" or record.get("reading_status") == "not-relevant":
        return False
    return record.get("status") == "interested" or record.get("reading_status") in {"must-cite", "method-reference"}


def _is_negative_seed(record: dict[str, Any]) -> bool:
    signals = record.get("signals", {}) if isinstance(record.get("signals", {}), dict) else {}
    # Archiving a single paper is independent of a request for fewer like it.
    return bool(signals.get("less_like_this"))


def adaptive_ranking_adjustment(
    paper: Any,
    profile: dict[str, Any],
    feedback: dict[str, Any] | None,
    library: list[Any] | None,
) -> tuple[int, list[str], set[str], list[str]]:
    """Score by similarity to positive/negative seed papers from feedback and library."""

    settings = adaptive_ranking_settings(profile)
    lang = profile_language(profile)
    if not settings["enabled"]:
        return 0, [], set(), []

    records = (feedback or {}).get("papers", {})
    if not records:
        return 0, [], set(), []
    library_by_id = {str(seed.id): seed for seed in library or [] if str(seed.id) in records}
    positive_seeds: list[Any] = []
    negative_seeds: list[Any] = []

    for paper_id, record in records.items():
        if not isinstance(record, dict) or str(paper_id) == str(paper.id):
            continue
        seed = library_by_id.get(str(paper_id)) or _feedback_record_to_seed(str(paper_id), record)
        if _is_negative_seed(record):
            negative_seeds.append(seed)
        elif _is_positive_seed(record):
            positive_seeds.append(seed)

    positive_seeds = positive_seeds[: settings["max_seed_papers"]]
    negative_seeds = negative_seeds[: settings["max_seed_papers"]]

    if not positive_seeds and not negative_seeds:
        return 0, [], set(), []

    target_tokens = _paper_affinity_tokens(paper)
    if len(target_tokens) < settings["min_overlap"]:
        return 0, [], set(), []

    def _best(seed_candidates: list[Any]) -> tuple[Any | None, list[str], int]:
        best_seed: Any | None = None
        best_overlap: list[str] = []
        best_score = 0
        for seed in seed_candidates:
            seed_tokens = _paper_affinity_tokens(seed)
            overlap = sorted(target_tokens & seed_tokens)
            overlap_count = len(overlap)
            if overlap_count < settings["min_overlap"]:
                continue
            score = overlap_count
            if score > best_score:
                best_seed = seed
                best_overlap = overlap
                best_score = score
        return best_seed, best_overlap, best_score

    positive_seed, positive_overlap, _ = _best(positive_seeds)
    negative_seed, negative_overlap, _ = _best(negative_seeds)

    delta = 0
    matched_terms: list[str] = []
    tags: set[str] = set()
    reasons: list[str] = []
    if positive_seed:
        strength = min(1.5, len(positive_overlap) / settings["min_overlap"])
        boost = max(1, round(settings["positive_weight"] * strength))
        delta += boost
        matched_terms.append(f"similar:{getattr(positive_seed, 'title', '')}")
        tags.add("adaptive")
        reasons.append(
            _msg(
                lang,
                f"反馈相似度加权：和已关注论文 `{getattr(positive_seed, 'title', '')}` 共享 {len(positive_overlap)} 个关键词"
                f"（{', '.join(positive_overlap[:6])}）。",
                f"Feedback similarity boost: shares {len(positive_overlap)} keywords with interested paper `{getattr(positive_seed, 'title', '')}`"
                f" ({', '.join(positive_overlap[:6])}).",
            )
        )
    if negative_seed:
        strength = min(1.5, len(negative_overlap) / settings["min_overlap"])
        penalty = max(1, round(settings["negative_weight"] * strength))
        delta -= penalty
        matched_terms.append(f"dissimilar:{getattr(negative_seed, 'title', '')}")
        tags.add("adaptive")
        reasons.append(
            _msg(
                lang,
                f"反馈相似度降权：和用户要求减少推荐的论文 `{getattr(negative_seed, 'title', '')}` 共享 {len(negative_overlap)} 个关键词"
                f"（{', '.join(negative_overlap[:6])}）。",
                f"Feedback similarity penalty: shares {len(negative_overlap)} keywords with a less-like-this paper `{getattr(negative_seed, 'title', '')}`"
                f" ({', '.join(negative_overlap[:6])}).",
            )
        )

    return delta, matched_terms, tags, reasons[:3]


def build_reasons(hits: list[_TermHit], paper: Any, lang: str = "en") -> list[str]:
    if not hits:
        return [_msg(lang, "没有命中当前 profile 的重点词，默认归档或低优先级。", "No high-priority profile terms matched; defaulting to archive or low priority.")]
    top_hits = sorted(hits, key=lambda h: abs(h.weight), reverse=True)[:4]
    reasons: list[str] = []
    for hit in top_hits:
        if hit.weight < 0:
            reasons.append(_msg(lang, f"降权：命中排除词 `{hit.term[1:]}`。", f"Penalty: matched exclusion term `{hit.term[1:]}`."))
        elif hit.field == "title":
            reasons.append(_msg(lang, f"标题命中 `{hit.term}`，与 `{hit.section}` 相关。", f"Title matched `{hit.term}` from `{hit.section}`."))
        elif hit.field.startswith("semantic"):
            overlap = f"；重叠词：{', '.join(hit.overlap[:6])}" if hit.overlap else ""
            overlap_en = f"; overlap: {', '.join(hit.overlap[:6])}" if hit.overlap else ""
            reasons.append(_msg(lang, f"语义匹配 `{hit.term}`，与 `{hit.section}` 相关{overlap}。", f"Semantic match `{hit.term}` from `{hit.section}`{overlap_en}."))
        elif hit.field == "alerts":
            reasons.append(_msg(lang, f"来自/关联重点 alert `{hit.term}`。", f"Linked to priority alert `{hit.term}`."))
        else:
            reasons.append(_msg(lang, f"摘要或来源命中 `{hit.term}`。", f"Abstract or source matched `{hit.term}`."))
    if getattr(paper, "occurrences", 0) > 1:
        reasons.append(_msg(lang, f"同一论文在 {paper.occurrences} 个 alert 记录中出现。", f"The same paper appeared in {paper.occurrences} alert records."))
    return reasons


def score_paper(
    paper: Any,
    profile: dict[str, Any],
    boost: str | None,
    feedback: dict[str, Any] | None = None,
    library: list[Any] | None = None,
) -> ScoreComputation:
    """Compute score + tier + reasons for one paper.

    Behavior mirrors the legacy scoring in `core.py` and updates the paper object in
    place so existing CLI, dashboard, and tests remain compatible.
    """

    lang = profile_language(profile)
    positive, negative = profile_terms(profile, boost)
    fields = _text_fields(paper)
    hits: list[_TermHit] = []
    components: list[ScoreComponent] = []
    score = 0

    # A surname, journal name or the subscription itself is not evidence of
    # a topic. Author and venue signals have their own rules below.
    content = {key: fields[key] for key in ("title", "snippet")}
    topics = [i for i in positive if i["section"] not in {"watch_authors", "runtime_boost"}]
    boosts = [i for i in positive if i["section"] == "runtime_boost"]
    for item in _concept_terms(topics, profile) + _concept_terms(boosts, profile):
        for field_name, field_text in content.items():
            term = next((v for v in item["variants"] if _matches(v, field_text)), None)
            if not term:
                continue
            weight = item["weight"] * (2 if field_name == "title" else 1)
            score += weight
            hits.append(_TermHit(term, weight, item["section"], field_name, item["tags"]))
            _record_hit(
                components, item["section"], weight, field_name, term,
                _msg(lang, f"标题/摘要命中：`{term}`。", f"Title/abstract matched `{term}`."),
                field_name,
            )
            break
        else:
            # Only explicitly requested semantic queries allow partial overlap.
            if item["section"] != "semantic_queries":
                continue
            term = item["term"]
            semantic = _semantic_term_hit(item, content)
            if semantic:
                weight, field_name, overlap = semantic
                score += weight
                tags = sorted(set(item.get("tags", [])) | {"semantic"})
                hits.append(_TermHit(term, weight, item["section"], field_name, tags, overlap))
                _record_hit(
                    components,
                    item["section"],
                    weight,
                    field_name,
                    term,
                    _msg(lang, f"语义匹配 `{term}`，字段 `{field_name}`。", f"Semantic match `{term}` in field `{field_name}`."),
                    field_name,
                )

    # Venue preferences apply only to research-topic matches in title/snippet.
    topic_terms = profile.get("venue_topic_terms", [])
    topic_match = any(_matches(str(t), value) for t in topic_terms for value in content.values())
    if topic_match:
        source = fields.get("authors_source", "")
        # Prefer the longest journal name so Nature Communications does not also
        # receive a Nature bonus. Require the venue field, not title mentions.
        venue_text = re.split(r"\s+[–—-]\s+", source, maxsplit=1)[-1] if re.search(r"\s+[–—-]\s+", source) else ""
        matches = [v for v in profile.get("watch_venues", []) if re.match(r"^" + re.escape(v["term"].lower()) + r"(?:\s*,|\s*$)", venue_text)]
        if matches:
            venue = max(matches, key=lambda v: len(v["term"]))
            weight = max(0, min(5, int(venue.get("weight", 3))))
            score += weight
            _record_hit(components, "watch_venues", weight, "authors_source", venue["term"], _msg(lang, f"研究主题相关且发表于关注期刊 `{venue['term']}`。", f"Relevant topic in watched venue `{venue['term']}`."), "authors_source")

    topical_score = score
    authors = [i for i in positive if i["section"] == "watch_authors"]
    for item in _concept_terms(authors, {}):
        term = item["term"]
        for field_name in ("authors_source", "alerts"):
            if not _matches(term, fields[field_name], allow_plural=False):
                continue
            weight = int(item.get("weight", 1))
            if field_name == "authors_source":
                weight *= 2
            elif field_name == "alerts":
                if topical_score < 4:
                    weight = 0
                else:
                    weight = min(weight, 2)
            if weight == 0:
                break
            score += weight
            hits.append(_TermHit(term, weight, item["section"], field_name, item.get("tags", [])))
            _record_hit(
                components,
                item["section"],
                weight,
                field_name,
                term,
                _msg(lang, f"watch_authors 命中 `{term}`。", f"watch_authors matched `{term}`."),
                field_name,
            )
            break

    for item in _concept_terms(negative, profile):
        for field_name, field_text in content.items():
            term = next((v for v in item["variants"] if _matches(v, field_text)), None)
            if term:
                weight = int(item.get("weight", 1))
                score -= weight
                hits.append(_TermHit(f"-{term}", -weight, "exclude_terms", field_name, []))
                _record_hit(
                    components,
                    "exclude_terms",
                    -weight,
                    field_name,
                    term,
                    _msg(lang, f"排除词 `{term}` 触发降权。", f"Exclusion term `{term}` triggered a penalty."),
                    field_name,
                )
                break

    if getattr(paper, "occurrences", 0) > 1:
        novelty = min(3, getattr(paper, "occurrences") - 1)
        score += novelty
        _record_hit(
            components,
            "novelty_signal",
            novelty,
            "paper",
            "occurrence",
            _msg(lang, f"重复出现 {getattr(paper, 'occurrences')} 次，叠加多源出现信号。", f"Appeared {getattr(paper, 'occurrences')} times, adding source recurrence signal."),
            "occurrences",
        )

    current_year = datetime.now().year
    if str(current_year) in fields["authors_source"] or str(current_year - 1) in fields["authors_source"]:
        score += 1
        _record_hit(
            components,
            "novelty_signal",
            1,
            "metadata",
            "year",
            _msg(lang, f"年份信号包含 {current_year}/{current_year - 1}，给予新近性加权。", f"Year signal includes {current_year}/{current_year - 1}, adding recency weight."),
            "authors_source",
        )

    if re.search(r"\b(review|survey|perspective|benchmark|dataset)\b", str(getattr(paper, "title", "")), re.I):
        score += 1
        _record_hit(
            components,
            "method_relevance",
            1,
            "title",
            "review",
            _msg(lang, "命中 `review/survey/benchmark/dataset` 等术语，给予 review 信号加权。", "Matched review/survey/benchmark/dataset terms, adding review signal."),
            "title",
        )

    feedback_delta, feedback_terms, feedback_tags, feedback_reasons, forced_tier = feedback_adjustment(paper, feedback, lang, profile)
    score += feedback_delta
    _record_hit(components, "feedback_similarity", feedback_delta, "feedback", "feedback", _msg(lang, "反馈信号影响。", "Feedback signals affected the score."), "feedback")

    adaptive_delta, adaptive_terms, adaptive_tags, adaptive_reasons = adaptive_ranking_adjustment(
        paper,
        profile,
        feedback,
        library,
    )
    score += adaptive_delta
    _record_hit(components, "feedback_similarity", adaptive_delta, "adaptive", "adaptive", _msg(lang, "反馈学习相似度影响。", "Adaptive feedback similarity affected the score."), "adaptive")

    thresholds = profile.get("tier_thresholds", {})
    must = int(thresholds.get("must_read", 8))
    skim = int(thresholds.get("skim", 3))

    tier = "Must read" if score >= must else "Skim" if score >= skim else "Archive"
    enforced_tier = None
    if forced_tier == "Must read":
        score = max(score, must)
        tier = "Must read"
        enforced_tier = "Must read"
    elif forced_tier == "Skim":
        tier = "Skim"
        enforced_tier = "Skim"
    elif forced_tier == "Archive":
        score = min(score, -20)
        tier = "Archive"
        enforced_tier = "Archive"

    matched_terms = sorted(
        {hit.term for hit in hits} | set(feedback_terms) | set(adaptive_terms),
        key=lambda t: t.lower(),
    )
    tags = sorted(
        {tag for hit in hits for tag in hit.tags} | set(feedback_tags) | set(adaptive_tags),
    )
    reasons = feedback_reasons + adaptive_reasons
    reasons.extend(build_reasons(hits, paper, lang) if hits or not (feedback_reasons or adaptive_reasons) else [])
    if not reasons:
        reasons = [_msg(lang, "没有命中当前 profile 的重点词，默认归档或低优先级。", "No high-priority profile terms matched; defaulting to archive or low priority.")]

    # Backward-compatible mutation for existing pipeline consumers.
    paper.score = score
    paper.tier = tier
    paper.matched_terms = matched_terms
    paper.tags = tags
    paper.reasons = reasons[:8]

    return ScoreComputation(
        total=score,
        matched_terms=matched_terms,
        tags=set(tags),
        reasons=reasons,
        forced_tier=forced_tier,
        components=components,
    )
