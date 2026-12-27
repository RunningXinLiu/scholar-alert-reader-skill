"""Full-period Gmail snapshots, separate from the incremental reading queue.

Only exact identifiers are used. These helpers never merge library records or
write to the human-maintained collections. Historical results provide identity
keys only; they never supply content for the current report.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .ingest.mail import SCHOLAR_SENDER


QUERY = f"from:{SCHOLAR_SENDER} newer_than:14d"
CONNECTOR = "Codex Gmail connector"
API = "Gmail API"
DOI = re.compile(r"(?<![\w.])10\.\d{4,9}/[^\s?#\"<>]+", re.I)
# Older ASCII-only title hashing assigned this same ID to every title without
# Latin letters or digits. Such a key by itself carries no identity evidence.
EMPTY_TITLE_ID = hashlib.sha1(b"").hexdigest()[:12]
ARTICLE_HOSTS = {
    "academic.oup.com", "pubs.geoscienceworld.org", "onepetro.org", "pubs.aip.org",
    "pubs.acs.org", "pubs.rsc.org", "www.emerald.com", "connectsci.au",
}


def _key(title: str) -> str:
    # Match the old stable id for ASCII titles, retaining non-Latin letters.
    text = unicodedata.normalize("NFKC", title).lower()
    normalized = re.sub(r"[\W_]+", " ", text).strip()
    if not normalized:
        raise ValueError("Missing paper title in Gmail result")
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:12]


def _publisher_doi(url: str) -> tuple[str, str]:
    """Return the DOI-like path tail and its publisher-specific DOI component."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return "", ""
    path = unquote(parsed.path).casefold()
    match = DOI.search(path)
    if not match:
        return "", ""
    raw = doi = match.group().rstrip(".,;")
    # Journal portals append a local record number, sometimes followed by a
    # filename. Keep nested DOI suffixes such as 10.1093/gji/ggag488 intact.
    if host in ARTICLE_HOSTS and re.search(r"/(?:advance-)?article(?:-abstract|-pdf)?/doi/$", path[:match.start()]):
        doi = re.sub(r"^(10\.\d{4,9}/.+)/\d{5,}(?:/[^/]+\.pdf)?$", r"\1", doi)
    elif host in {"www.frontiersin.org", "frontiersin.org"} and doi.startswith("10.3389/"):
        doi = re.sub(r"/(?:full|pdf)$", "", doi)
    elif host == "iopscience.iop.org" and path.startswith("/article/"):
        doi = doi.removesuffix("/pdf")
    elif "/article/pdf/preview/" in path[:match.start()]:
        doi = doi.removesuffix(".pdf")
    return raw, doi


def record_doi(record: dict) -> str:
    """Only bibliographic fields or the destination URL can identify a paper."""
    meta = record.get("metadata") or {}
    values = [record.get("doi"), meta.get("doi")]
    for provider in ("zotero", "bibtex", "ris", "openalex", "crossref", "web"):
        if isinstance(meta.get(provider), dict):
            values.append(meta[provider].get("doi"))
    url = str(record.get("url") or "")
    raw, canonical = _publisher_doi(url)
    # Old Gmail records may have cached the untrimmed path in metadata. Do
    # not strip arbitrary trailing numbers or slashes in bibliographic DOIs.
    if isinstance(meta.get("gmail"), dict):
        cached = str(meta["gmail"].get("doi") or "")
        values.append(canonical if cached.casefold() == raw else cached)
    values.append(canonical)
    try:
        parts = urlsplit(url)
        values.extend(pair.split("=", 1)[1] for pair in parts.query.split("&")
                      if pair.lower().startswith(("doi=", "id=")))
    except ValueError:
        pass
    for value in values:
        if isinstance(value, str) and "://" in value:
            _, value = _publisher_doi(value)
        match = DOI.search(unquote(str(value or "")))
        if match:
            return match.group().casefold().rstrip(".,;")
    return ""


def _title_ids(record: dict) -> set[str]:
    ids = {_key(record["title"])}
    ids.update((record.get("metadata") or {}).get("gmail", {}).get("title_ids", []))
    ids.discard(EMPTY_TITLE_ID)
    return ids


def deduplicate(papers: list) -> list:
    """Group DOI records before assigning title-only entries, independent of order."""
    by_title = defaultdict(set)
    rows = []
    for paper in papers:
        doi = record_doi(vars(paper))
        key = _key(paper.title)
        if doi:
            by_title[key].add(doi)
        rows.append((paper, key, doi))
    by_key = {}
    # A title-only entry cannot decide between two conflicting, explicit DOIs.
    for paper, key, doi in sorted(rows, key=lambda row: not row[2]):
        if not doi and len(by_title[key]) == 1:
            doi = next(iter(by_title[key]))
        identity = doi or key
        if identity not in by_key:
            by_key[identity] = paper
            paper.id = key
            if len(by_title[key]) > 1 and doi:
                paper.id = hashlib.sha256(doi.encode()).hexdigest()[:12]
            info = paper.metadata.setdefault("gmail", {})
            if doi:
                info["doi"] = doi
            info["title_ids"] = sorted(_title_ids(vars(paper)))
            continue
        existing = by_key[identity]
        info = existing.metadata["gmail"]
        info["title_ids"] = sorted(set(info["title_ids"]) | _title_ids(vars(paper)))
        existing.alerts = list(dict.fromkeys(existing.alerts + paper.alerts))
        existing.occurrences += paper.occurrences
        dates = [d for d in (existing.first_seen, existing.last_seen,
                             paper.first_seen, paper.last_seen) if d]
        if dates:
            existing.first_seen, existing.last_seen = min(dates), max(dates)
        if len(paper.snippet) > len(existing.snippet):
            existing.snippet = paper.snippet
        if not existing.authors_source:
            existing.authors_source = paper.authors_source
        if not existing.url:
            existing.url, existing.scholar_url = paper.url, paper.scholar_url
    return list(by_key.values())


def connector_counts(*, query: str, start: datetime, end: datetime, matched: int,
                     read: int, failed: int, pages: int, pagination_complete: bool) -> dict:
    return {
        "gmail_query": query, "gmail_limited": 0, "gmail_pages": pages,
        "gmail_pagination_complete": pagination_complete, "gmail_since_days": 14,
        "gmail_message_ids": matched, "gmail_raw_messages": read, "gmail_failed": failed,
        "gmail_window_start": start.isoformat(), "gmail_window_end": end.isoformat(),
    }


def _check_counts(c: dict) -> None:
    start, end = (datetime.fromisoformat(c.get("gmail_window_" + k, "")) for k in ("start", "end"))
    if start.tzinfo is None or end.tzinfo is None or end - start != timedelta(days=14):
        raise ValueError("Invalid 14-day Gmail window")
    absolute = f"from:{SCHOLAR_SENDER} after:{int(start.timestamp())} before:{int(end.timestamp())}"
    if c.get("gmail_query") not in (QUERY, absolute) or c.get("gmail_limited") != 0 or c.get("gmail_since_days") != 14:
        raise ValueError("Expected an unrestricted 14-day Scholar Alert query")
    if c.get("gmail_pagination_complete") is not True or not c.get("gmail_pages", 0) >= 1:
        raise ValueError("Incomplete Gmail pagination")
    if (not isinstance(c.get("gmail_message_ids"), int) or c["gmail_message_ids"] < 0
            or c["gmail_message_ids"] != c.get("gmail_raw_messages")
            or c.get("gmail_failed") != 0 or c.get("gmail_parse_failed", 0) != 0
            or c.get("gmail_duplicate_ids", 0) != 0):
        raise ValueError("Incomplete Gmail retrieval or parsing")


def _full_api_window(counts: dict) -> bool:
    # Limited probes and custom filters are still supported by the generic CLI.
    # Absolute queries must match the recorded timestamps in _check_counts.
    query = counts.get("gmail_query", "")
    return not counts.get("gmail_limited") and (
        query == QUERY or query.startswith(f"from:{SCHOLAR_SENDER} after:")
    )


def validate_window(summary: dict, window_bytes: bytes) -> list[dict]:
    """Validate coverage and snapshot identity. Caller checks freshness for this invocation."""
    if summary.get("source") not in (API, CONNECTOR) or not summary.get("source_gmail"):
        raise ValueError("Expected a Gmail source")
    c = summary.get("source_counts") or {}
    _check_counts(c)
    generated = datetime.fromisoformat(summary.get("generated_at", ""))
    if generated.tzinfo is None or generated < datetime.fromisoformat(c["gmail_window_end"]):
        raise ValueError("Invalid Gmail generation time")
    if hashlib.sha256(window_bytes).hexdigest() != summary.get("window_papers_sha256"):
        raise ValueError("Mismatched Gmail snapshot and summary")
    rows = json.loads(window_bytes)
    if not isinstance(rows, list) or len(rows) != summary.get("unique_papers_before_state_filter"):
        raise ValueError("Invalid Gmail unique total")
    if bool(rows) != bool(c["gmail_message_ids"]):
        raise ValueError("Gmail message and extracted paper totals disagree")
    if any(not isinstance(row, dict) or type(row.get("is_new")) is not bool
           or not row.get("id") or not row.get("title") for row in rows):
        raise ValueError("Missing Gmail paper fields")
    if len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Duplicate paper ids in Gmail snapshot")
    dois = [doi for row in rows if (doi := record_doi(row))]
    if len(dois) != len(set(dois)):
        raise ValueError("Duplicate DOIs in Gmail snapshot")
    if "entries" in c and sum(row.get("occurrences", 0) for row in rows) != c["entries"]:
        raise ValueError("Gmail entry count disagrees with the deduplicated snapshot")
    if sum(r["is_new"] for r in rows) != summary.get("new_papers_before_state_filter"):
        raise ValueError("Invalid Gmail additions total")
    if Counter(r["tier"] for r in rows) != summary.get("window_tier_counts"):
        raise ValueError("Invalid Gmail tier counts")
    return rows


def _historical_rows(folder: Path) -> list[dict]:
    summary = json.loads((folder / "summary.json").read_bytes())
    if "window_papers_sha256" in summary:
        counts = summary.get("source_counts", {})
        if counts.get("gmail_limited") or counts.get("gmail_since_days") != 14:
            return []
        if summary.get("source") == API and not _full_api_window(counts):
            return []
        return validate_window(summary, (folder / "window_papers.json").read_bytes())
    # Legacy exports can attest to exhaustive pagination in their source label.
    matched = summary.get("messages_matched", summary.get("messages"))
    legacy_complete = str(summary.get("source", "")).casefold() == (
        f"{CONNECTOR}; all pages and messages read".casefold()
    )
    failed = summary.get("messages_failed", 0 if legacy_complete else None)
    if not (summary.get("query") == QUERY and "gmail" in str(summary.get("source")).lower()
            and isinstance(matched, int) and matched >= 0 and matched == summary.get("messages_read")
            and failed == 0):
        return []
    rows = json.loads((folder / "papers.json").read_bytes())
    if not isinstance(rows, list) or len(rows) != summary.get("unique_papers"):
        raise ValueError(f"Inconsistent previous Gmail paper count in {folder.name}")
    return rows


class Baseline:
    """Exact, pre-retrieval identity index retaining previous IDs for feedback."""

    def __init__(self, state_file: Path, kb_dir: Path, library: list, feedback: dict):
        self.state = json.loads(state_file.read_bytes()) if state_file.exists() else {"seen_ids": []}
        if not isinstance(self.state.get("seen_ids"), list):
            raise ValueError("Cannot verify Gmail additions: invalid seen_ids state")
        self.ids = set(self.state["seen_ids"]) - {EMPTY_TITLE_ID}
        self.doi_ids = {doi: pid for doi, pid in self.state.get("gmail_doi_ids", {}).items()
                        if pid != EMPTY_TITLE_ID}
        self.title_ids = defaultdict(set)
        self.id_dois = defaultdict(set)
        self.snapshots = []
        self.warnings = []
        for doi, paper_id in self.doi_ids.items():
            self.id_dois[paper_id].add(doi)
        for key, ids in self.state.get("gmail_title_ids", {}).items():
            self.title_ids[key].update(pid for pid in ids if pid != EMPTY_TITLE_ID)
        for paper in library:
            self.add(vars(paper))
        for key, rec in feedback.get("papers", {}).items():
            if rec.get("title"):
                self.add({**rec, "id": key})
        root = kb_dir.parent / "reader_out"
        for folder in sorted(root.glob("*")):
            if folder.name.startswith(("weekly-", "connector-")) or folder.name == "daily":
                if not (folder / "summary.json").is_file():
                    continue
                try:
                    rows = _historical_rows(folder)
                except (ValueError, FileNotFoundError):
                    # A crash can tear the mutable daily cache. Never trust the
                    # mismatched pair or silently skip an archived weekly run.
                    if folder.name != "daily":
                        raise
                    self.warnings.append("daily 缓存不完整，新增统计未使用该缓存。")
                    continue
                if rows:
                    self.snapshots.append(folder.name)
                    for row in rows:
                        self.add(row)

    def add(self, row: dict) -> None:
        paper_id = row["id"]
        if paper_id == EMPTY_TITLE_ID:
            paper_id = _key(row["title"])
        self.ids.add(paper_id)
        doi = record_doi(row)
        if doi:
            self.doi_ids.setdefault(doi, paper_id)
            self.id_dois[paper_id].add(doi)
        for key in _title_ids(row):
            self.title_ids[key].add(paper_id)

    def mark(self, papers: list) -> None:
        by_title = defaultdict(set)
        for paper in papers:
            if doi := record_doi(vars(paper)):
                for key in _title_ids(vars(paper)):
                    by_title[key].add(doi)
        claimed = set()
        for paper in papers:
            doi = record_doi(vars(paper))
            candidates = set()
            for key in _title_ids(vars(paper)):
                matches = set(self.title_ids.get(key, ()))
                if key in self.ids:
                    matches.add(key)
                # A title can bridge distinct DOI records across runs too.
                # Preserve a separate, previously ambiguous title-only entry.
                known = by_title[key].union(*(self.id_dois.get(pid, ()) for pid in matches))
                if len(known) > 1:
                    if doi:
                        continue
                    matches = {pid for pid in matches if not self.id_dois.get(pid)}
                candidates.update(matches)
            prior = self.doi_ids.get(doi)
            if not prior and len(candidates) == 1:
                prior = next(iter(candidates))
            if prior and prior not in claimed:
                paper.id = prior
                paper.is_new = False
            else:
                paper.is_new = True
                if paper.id in self.ids or paper.id in claimed:
                    paper.id = hashlib.sha256((doi or "title:" + paper.id).encode()).hexdigest()[:12]
            claimed.add(paper.id)

    def state_after(self, papers: list) -> dict:
        # Retain exact cross-title lookups for Archive items too. Do not copy the
        # connector history or feedback wholesale into the reader's seen state.
        updated = dict(self.state)
        ids = set(updated["seen_ids"])
        doi_ids = dict(updated.get("gmail_doi_ids", {}))
        title_ids = dict(updated.get("gmail_title_ids", {}))
        for paper in papers:
            ids.add(paper.id)
            doi = record_doi(vars(paper))
            if doi and doi_ids.get(doi, EMPTY_TITLE_ID) == EMPTY_TITLE_ID:
                doi_ids[doi] = paper.id
            for key in _title_ids(vars(paper)):
                if key != paper.id:
                    title_ids[key] = sorted(set(title_ids.get(key, [])) | {paper.id})
        updated.update(updated_at=datetime.now().astimezone().isoformat(timespec="seconds"),
                       seen_ids=sorted(ids), gmail_doi_ids=doi_ids, gmail_title_ids=title_ids)
        return updated


def window_fields(papers: list, baseline: Baseline) -> dict:
    return {
        "unique_papers_before_state_filter": len(papers),
        "new_papers_before_state_filter": sum(p.is_new for p in papers),
        "window_tier_counts": dict(Counter(p.tier for p in papers)),
        "baseline_record_ids": len(baseline.ids), "baseline_snapshots": baseline.snapshots,
        "baseline_warnings": baseline.warnings,
        "deduplication": "DOI first, normalized Unicode title second",
    }


def build_window(papers: list, *, project_dir: Path, source_counts: dict,
                 profile: dict | None = None) -> tuple[list, dict]:
    """Rank fresh connector results without advancing the primary reader state."""
    from . import core
    _check_counts(source_counts)
    kb = project_dir / "knowledge_base"
    config = project_dir / "profiles"
    if profile is None:
        profile = core.load_profile(config / "research_profile.json")
    feedback = core.load_feedback(kb / "feedback.json")
    library = core.load_paper_library(kb)
    baseline = Baseline(config / "seen_papers.json", kb, library, feedback)
    all_papers = deduplicate(papers)
    baseline.mark(all_papers)
    all_papers = core.rank_papers(all_papers, profile, None, feedback, library)
    summary = {
        "source": CONNECTOR, "source_gmail": True, "source_counts": source_counts,
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "only_new": False, "papers_in_digest": len(all_papers),
        "tier_counts": dict(core.counts_by_tier(all_papers)),
        "knowledge_base_updated": False, "seen_state_updated": False,
        **window_fields(all_papers, baseline),
    }
    return all_papers, summary


def write_window(out_dir: Path, papers: list, summary: dict, *, snapshot_only: bool = False) -> None:
    """Bind the exact unfiltered bytes to this summary, including a valid empty result."""
    payload = (json.dumps([asdict(p) for p in papers], ensure_ascii=False, indent=2) + "\n").encode()
    summary["window_papers_sha256"] = hashlib.sha256(payload).hexdigest()
    if not snapshot_only or _full_api_window(summary["source_counts"]):
        validate_window(summary, payload)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "window_papers.json").write_bytes(payload)
    if not snapshot_only:
        from .core import save_json
        (out_dir / "papers.json").write_bytes(payload)
        save_json(out_dir / "summary.json", summary)
