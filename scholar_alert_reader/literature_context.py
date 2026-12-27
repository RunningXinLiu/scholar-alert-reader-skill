"""Read-only, local discovery hints. No record merges or claims about paper contents."""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any, Iterable

from .coverage import record_doi
from .duplicates import normalize_title, title_tokens
from .ingest.bibtex import parse_bibtex_entries


def _doi(paper: dict) -> str:
    if not isinstance(paper.get("metadata", {}), dict):
        paper = {**paper, "metadata": {}}
    if paper.get("DOI") or paper.get("URL"):
        paper = {**paper, "doi": paper.get("doi") or paper.get("DOI"), "url": paper.get("url") or paper.get("URL")}
    return record_doi(paper)


def _records(path: Path) -> Iterable[dict]:
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in {".bib", ".bibtex"}:
        return parse_bibtex_entries(text)
    if path.suffix.lower() == ".jsonl":
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        rows = json.loads(text)
    if isinstance(rows, dict):
        rows = rows.get("papers", rows.get("items"))
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Unrecognized bibliography")
    return rows


def _paper_note(path: Path) -> dict:
    """Read only the paper template's simple frontmatter and optional first heading."""
    with path.open(encoding="utf-8-sig") as stream:
        if stream.readline().strip() != "---":
            return {}
        row: dict[str, Any] = {"paper_ids": []}
        in_ids = False
        for line in stream:
            if line.strip() == "---":
                break
            if in_ids and line.lstrip().startswith("- "):
                row["paper_ids"].append(line.lstrip()[2:].strip().strip("\"'"))
                continue
            key, _, raw = line.partition(":")
            value = raw.strip().strip("\"'")
            in_ids = key in {"paper_id", "paper_ids"}
            if in_ids:
                row["paper_ids"].extend(s.strip().strip("\"'") for s in value.strip("[]").split(",") if s.strip())
            elif key.lower() in {"title", "doi", "node_type"}:
                row[key.lower()] = value
        else:
            return {}
        if row.get("node_type", "paper_note") != "paper_note":
            return {}
        if not row.get("title"):
            first = next((line.strip() for line in stream if line.strip()), "")
            if first.startswith("# ") and first != "# Paper title":
                row["title"] = first[2:].strip()
        return row


def _terms(title: str) -> set[str]:
    words = set(title_tokens(title, significant=True))
    for chars in re.findall(r"[\u3400-\u9fff]{2,}", title):
        words.update(chars[i:i + 2] for i in range(len(chars) - 1))
    return {word for word in words if not word.isdigit()}


@dataclass
class _Entry:
    source: str
    title: str
    key: str
    doi: str
    terms: set[str]


class LiteratureContext:
    """Index a retained library, one local Zotero export and curated paper notes."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.source_notes: list[str] = []
        self._entries: list[_Entry] = []
        self._titles: dict[str, set[int]] = defaultdict(set)
        self._dois: dict[str, set[int]] = defaultdict(set)
        self._ids: dict[str, set[int]] = defaultdict(set)
        self._tokens: dict[str, set[int]] = defaultdict(set)

    @classmethod
    def load(
        cls, library_path: Path | str | None = None, zotero_path: Path | str | None = None,
        obsidian_dir: Path | str | None = None, *, exclude_ids: Iterable[str] = (),
    ) -> LiteratureContext:
        """Pass pre-run library or exclude IDs first added by the current run."""
        index = cls()
        excluded = set(exclude_ids)
        for source, location in [("Zotero", zotero_path), ("Scholar", library_path), ("Obsidian", obsidian_dir)]:
            if not location:
                continue
            path = Path(location).expanduser()
            before = len(index._entries)
            try:
                if source == "Obsidian":
                    if not path.is_dir():
                        raise NotADirectoryError
                    for note in sorted(path.rglob("*.md")):
                        if note.name.lower() == "readme.md" or note.is_symlink():
                            continue
                        try:
                            index._add(source, _paper_note(note))
                        except (OSError, UnicodeError):
                            if "Obsidian 部分笔记无法读取。" not in index.warnings:
                                index.warnings.append("Obsidian 部分笔记无法读取。")
                    label = "Obsidian 人工笔记"
                else:
                    modified = datetime.fromtimestamp(path.stat().st_mtime).date()
                    for row in _records(path):
                        if source == "Scholar" and str(row.get("id") or "") in excluded:
                            continue
                        index._add(source, row)
                    label = f"{source} 本地快照（文件修改于 {modified}）"
                index.source_notes.append(f"{label}可比对 {len(index._entries) - before} 条")
            except (OSError, ValueError):
                index.warnings.append(f"{source} 本地索引不可用，无法判断是否已有记录。")
        return index

    def _add(self, source: str, row: dict) -> None:
        title = " ".join(str(row.get("title") or "").split())
        key, doi = normalize_title(title), _doi(row)
        ids = row.get("paper_ids", []) if source == "Obsidian" else []
        if not (key or doi or ids):
            return
        index = len(self._entries)
        terms = _terms(title)
        self._entries.append(_Entry(source, title, key, doi, terms))
        if key:
            self._titles[key].add(index)
        if doi:
            self._dois[doi].add(index)
        for paper_id in ids:
            self._ids[paper_id].add(index)
        for term in terms:
            self._tokens[term].add(index)

    def lookup(self, paper: dict, limit: int = 2) -> dict:
        """Find exact matches and title-overlap hints. DOI conflicts never match by title."""
        title = str(paper.get("title") or "")
        key, doi = normalize_title(title), _doi(paper)
        paper_id = str(paper.get("id") or paper.get("paper_id") or "")
        matches: dict[str, str] = {}
        warnings = list(self.warnings)
        exact = set()
        same_title = self._titles.get(key, ())
        ambiguous = not doi and len({self._entries[i].doi for i in same_title if self._entries[i].doi}) > 1
        if ambiguous:
            warnings.append("同一规范化标题对应多个 DOI，需核实身份后再判断是否已收录。")
        for method, rows in [("DOI", self._dois.get(doi, ())), ("规范化标题", self._titles.get(key, ())),
                             ("笔记记录的论文 ID", self._ids.get(paper_id, ()))]:
            for idx in sorted(rows):
                row = self._entries[idx]
                exact.add(idx)
                if ambiguous and method == "规范化标题":
                    continue
                if doi and row.doi and doi != row.doi:
                    warnings.append(f"{row.source} 的{method}相同但 DOI 冲突，请人工核对。")
                elif row.source != "Scholar" or paper.get("is_new") is not True:
                    matches.setdefault(row.source, method)

        related: list[dict] = []
        if limit > 0:
            terms = _terms(title)
            counts = Counter(i for term in terms for i in self._tokens.get(term, ()) if i not in exact)
            ranked = []
            for idx, n in counts.items():
                row = self._entries[idx]
                if n < 2 or n / len(terms | row.terms) < 0.25:
                    continue
                shared = sorted(terms & row.terms, key=lambda t: (len(self._tokens[t]), t))
                score = sum(math.log1p(len(self._entries) / len(self._tokens[t])) for t in shared)
                ranked.append((-score / math.sqrt(len(row.terms)), idx, shared))
            seen_keys, seen_dois = {key}, {doi} - {""}
            for _, idx, shared in sorted(ranked):
                row = self._entries[idx]
                if row.key in seen_keys or row.doi in seen_dois:
                    continue
                related.append({"title": row.title, "source": row.source, "basis": "标题共有词：" + "、".join(shared[:4])})
                seen_keys.add(row.key)
                if row.doi:
                    seen_dois.add(row.doi)
                if len(related) >= limit:
                    break
        return {"known_in": list(matches), "known_basis": matches, "related": related, "warnings": list(dict.fromkeys(warnings))}


def _window(report: dict) -> tuple[datetime, datetime] | None:
    if not isinstance(report, dict) or report.get("complete") is not True or not report.get("history_profile"):
        return None
    rows = report.get("history")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not (row.get("title") or _doi(row))
        or not isinstance(row.get("topics"), list) or not all(isinstance(t, str) for t in row["topics"])
        for row in rows
    ):
        return None
    try:
        start = datetime.fromisoformat(str(report["window_start"]).replace("Z", "+00:00"))
        end = datetime.fromisoformat(str(report["window_end"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return None
    return (start, end) if start.tzinfo and end.tzinfo and start < end else None


def _topic_sets(rows: list[dict]) -> list[set[str]]:
    """Prefer DOI, falling back to title only if it doesn't bridge conflicting DOIs."""
    by_title: dict[str, set[str]] = defaultdict(set)
    for paper in rows:
        key, doi = normalize_title(paper.get("title")), _doi(paper)
        if key and doi:
            by_title[key].add(doi)
    papers: dict[tuple[str, str], set[str]] = defaultdict(set)
    for row in rows:
        key, doi = normalize_title(row.get("title")), _doi(row)
        if not doi and len(by_title[key]) == 1:
            doi = next(iter(by_title[key]))
        papers[("doi", doi) if doi else ("title", key)].update(t.strip() for t in row["topics"] if t.strip())
    return list(papers.values())


def _topic_counts(rows: list[dict]) -> tuple[Counter, int]:
    papers = _topic_sets(rows)
    return Counter(topic for topics in papers for topic in topics), len(papers)


def compare_history(current: dict, previous: Iterable[dict]) -> list[str]:
    """Compare with the latest completed, comparable nonoverlapping window only."""
    window = _window(current)
    if not window:
        return ["本期缺少完整、可复核的窗口或分类配置，未作趋势比较。"]
    start, end = window
    baseline = None
    for report in previous:
        dates = _window(report)
        if not dates or report["history_profile"] != current["history_profile"]:
            continue
        left, right = dates
        if right <= start and right - left == end - start and (baseline is None or right > baseline[1]):
            baseline = left, right, report
    if baseline is None:
        return ["暂缺同一分类规则下等长且不重叠的完整历史窗口，待积累后比较。"]
    left, right, old = baseline
    before, n0 = _topic_counts(old["history"])
    after, n1 = _topic_counts(current["history"])
    if not n0 or not n1:
        return ["至少一个窗口没有去重论文，暂不比较主题占比。"]
    topics = sorted(before.keys() | after.keys(), key=lambda t: (-abs(after[t] / n1 - before[t] / n0), t))
    if not topics:
        return ["两个窗口均无主题命中，暂不比较主题占比。"]
    notes = [
        f"基准期 [{left.isoformat()}, {right.isoformat()}) 与本期分别按论文去重。"
        "只反映订阅来信的主题占比，同一篇可命中多个主题或在两期出现。"
    ]
    for topic in topics[:3]:
        delta = 100 * (after[topic] / n1 - before[topic] / n0)
        notes.append(f"{topic}　{before[topic]}/{n0} → {after[topic]}/{n1}（{delta:+.1f} 个百分点）")
    common = next((t for t in topics if before[t] and after[t]), None)
    if common:
        notes.append(f"待核实：两期都有“{common}”线索。先排除重复提醒，再核对原文能否在相同数据和评价指标下比较方法。")
    else:
        notes.append("待核实：先检查订阅与样本构成是否变化，另行检索后再判断研究机会。")
    return notes


def _duration(value: timedelta) -> str:
    parts = []
    if value.days:
        parts.append(f"{value.days} 天")
    if value.seconds or value.microseconds:
        parts.append(str(value - timedelta(days=value.days)))
    return " ".join(parts)


def aggregate_history(current: dict, previous: Iterable[dict]) -> list[str]:
    """Combine two fortnight snapshots. Report scheduler drift, never impute missing time."""
    period = timedelta(days=14)
    window = _window(current)
    if not window or window[1] - window[0] != period:
        return ["缺少本期完整的 14 天窗口，未作月度汇总。"]
    start, end = window
    nearest = None
    for report in previous:
        dates = _window(report)
        if not dates or report["history_profile"] != current["history_profile"]:
            continue
        left, right = dates
        shift = start - right
        if right - left != period or abs(shift) >= timedelta(days=1):
            continue
        if nearest is None or abs(shift) < abs(nearest[0]):
            nearest = shift, left, right, report
    if nearest is None:
        return ["暂缺同一分类规则下与本期相邻的完整 14 天窗口，未作月度汇总。"]
    shift, left, right, old = nearest
    if not shift:
        coverage = f"连续 28 天 [{left.isoformat()}, {end.isoformat()})"
    else:
        drift = f"空档 {_duration(shift)}" if shift > timedelta(0) else f"重叠 {_duration(-shift)}"
        coverage = (f"两期 [{left.isoformat()}, {right.isoformat()}) 和 [{start.isoformat()}, {end.isoformat()})"
                    f" 有{drift}，实际覆盖 {_duration(period * 2 + min(shift, timedelta(0)))}，不作完整 28 天统计")
    papers = _topic_sets(old["history"] + current["history"])
    notes = [f"{coverage}。两期订阅来信合并去重后共 {len(papers)} 篇，范围限于已有提醒。"]
    topics = Counter(t for tags in papers for t in sorted(tags))
    if topics:
        notes.append("主题命中（可交叉）　" + "，".join(f"{t} {n} 篇" for t, n in topics.most_common(3)))
        pairs = Counter(pair for tags in papers for pair in combinations(sorted(tags), 2))
        if pairs:
            (one, two), count = pairs.most_common(1)[0]
            notes.append(f"交叉阅读线索　{count} 篇同时命中“{one}”与“{two}”。请核对原文是否真正联合使用了两者，或仅在背景中提及。")
        else:
            notes.append("尚无同时命中多个主题的记录。建议跨主题检索核实，不能据此判断存在研究空白。")
    return notes
