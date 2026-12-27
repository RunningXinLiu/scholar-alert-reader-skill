"""Validate a paginated Gmail connector export before creating a read-only snapshot."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import json

from . import core, coverage
from .ingest.mail import clean_html, resolve_scholar_url


def import_connector(project: Path, folder: Path, stream) -> None:
    # JSON lines keep OAuth data, envelopes, raw mail, and HTML bodies out of run outputs.
    meta = json.loads(next(stream))
    ids = meta["ids"]
    expected = set(ids)
    if len(expected) != len(ids) or not meta.get("complete") or any(not i for i in expected):
        raise ValueError("Gmail search did not exhaust unique IDs")
    start, end = (datetime.fromtimestamp(meta[k]).astimezone() for k in ("start", "end"))
    papers = []
    for line in stream:
        row = json.loads(line)
        if row["id"] not in expected:
            raise ValueError("Unexpected or repeated message")
        expected.remove(row["id"])
        timestamp = datetime.fromtimestamp(row["ts"] / 1000).astimezone()
        if not start <= timestamp < end:
            raise ValueError("Outside requested Gmail window")
        if row["titles"] != len(row["entries"]) or not row["titles"]:
            raise ValueError("Unparsed Scholar titles")
        for href, title, source, snippet in row["entries"]:
            url, _ = resolve_scholar_url(href)
            title = clean_html(title)
            if not title:
                raise ValueError("Missing title")
            day = timestamp.date().isoformat()
            papers.append(core.Paper(
                id=core.stable_id(title), title=title, authors_source=clean_html(source),
                snippet=clean_html(snippet), url=url, scholar_url="", first_seen=day, last_seen=day,
                alerts=[], occurrences=1,
            ))
    if expected:
        raise ValueError(f"{len(expected)} missing messages")
    counts = coverage.connector_counts(query=meta["query"], start=start, end=end,
                                       matched=len(ids), read=len(ids), failed=0,
                                       pages=meta["pages"], pagination_complete=meta["complete"])
    counts["entries"] = len(papers)
    ranked, summary = coverage.build_window(papers, project_dir=project, source_counts=counts)
    folder.mkdir(parents=True, exist_ok=False)
    coverage.write_window(folder, ranked, summary)
