"""Project questions, bounded review slates and traceable Chinese reading briefs."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from . import coverage, literature_context as context
from .connector_window import import_connector
from .triage_feedback import active_preferences, is_deferred, process_feedback


GROUPS = {"priority": ("优先读", 3), "skim": ("快速浏览", 5),
          "challenge": ("值得检验的假设", 2), "explore": ("跨方向线索", 2)}


def load(path: Path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def key(value):
    return " " + " ".join(re.findall(r"[^\W_]+", value.casefold())) + " "


def hits(text, terms):
    return list(dict.fromkeys(t for t in terms if t.strip() and key(t) in text))


def topics(paper, questions):
    title = key(paper["title"])
    text = title + key(paper.get("snippet", ""))
    matches = []
    for q in questions:
        anchors = hits(text, q["anchors"])
        if not anchors or (q.get("requires") and not hits(text, q["requires"])):
            continue
        signals = hits(text, q["signals"])
        strength = min(2, len(anchors)) + min(3, len(signals)) * 2
        strength += 2 * bool(hits(title, anchors)) + 2 * bool(hits(title, signals))
        strength += 3 * bool(hits(text, q.get("focus", [])))
        matches.append({"name": q["name"], "question": q["question"], "check": q["check"],
                        "hits": list(dict.fromkeys(anchors + signals)), "direct": bool(signals),
                        "strength": strength + q["priority"]})
    return sorted(matches, key=lambda m: (m["direct"], m["strength"]), reverse=True)


def closed(state):
    return (state.get("status") == "archive" or state.get("priority_override") in {"archive", "Archive"}
            or state.get("reading_status") in {"read", "method-reference", "must-cite",
                                               "not-relevant", "background-only"})


def shortlist(papers, config, feedback, today, shown):
    """Preserve recall in a full history while giving every question review slots."""
    questions = [q for q in config["questions"] if q.get("enabled", True) and
                 (not q.get("until") or today < date.fromisoformat(q["until"]))]
    if not questions or len({q["name"] for q in questions}) != len(questions):
        raise ValueError("Expected distinct active questions")
    prefs = active_preferences(feedback, today)
    pool, history = [], []
    for p in papers:
        text = key(p["title"]) + key(p.get("snippet", ""))
        matches = topics(p, questions)
        tags = [m["name"] for m in matches if m["direct"]]
        history.append({"id": p["id"], "title": p["title"], "doi": coverage.record_doi(p),
                        "topics": tags})
        state = feedback.get("papers", {}).get(p["id"], {})
        if closed(state) or is_deferred(state, today) or state.get("defer_until"):
            continue
        if p["id"] in shown:
            continue
        watch = hits(text, config.get("challenge", []))
        adjacent = hits(text, config.get("explore", []))
        selected_prefs = [s for s in prefs if key(s["term"]) in text or s["term"] in tags]
        delta = sum(7 if s["direction"] == "more" else -7 for s in selected_prefs)
        explicit = state.get("status") == "interested" or state.get("priority_override") in {"must_read", "Must read"}
        if not (tags or adjacent or explicit or delta > 0 or (matches and p["tier"] == "Must read")):
            continue
        value = 4 * p["is_new"] + min(6, p["score"] / 5) + max(-10, min(delta, 10)) + 5 * explicit
        value += matches[0]["strength"] if matches else 0
        pool.append({**{k: p.get(k, "") for k in ("id", "title", "url", "authors_source",
                                                   "snippet", "tier", "score", "is_new")},
                     "doi": history[-1]["doi"], "topics": tags, "questions": matches[:3],
                     "challenge": watch, "explore": adjacent, "preferences": selected_prefs,
                     "projects": state.get("projects", []), "skim_only": state.get("priority_override") in {"skim", "Skim"},
                     "relevance": round(value, 2)})
    pool.sort(key=lambda item: (-item["relevance"], item["id"]))
    chosen = {}
    for q in questions:
        for p in [p for p in pool if q["name"] in p["topics"]][:5]:
            chosen[p["id"]] = p
    for name, limit in [("challenge", 5), ("explore", 5), ("preferences", 3), ("id", 8)]:
        for p in [p for p in pool if p[name] and p["id"] not in chosen][:limit]:
            chosen[p["id"]] = p
    profile = hashlib.sha256(json.dumps([1, questions], sort_keys=True).encode()).hexdigest()
    return list(chosen.values()), history, profile


def read_window(folder, now):
    summary = load(folder / "summary.json")
    papers = coverage.validate_window(summary, (folder / "window_papers.json").read_bytes())
    counts = summary["source_counts"]
    # A previous weekly digest or a one-message probe cannot serve as input.
    end = datetime.fromisoformat(counts["gmail_window_end"])
    if not end <= datetime.fromisoformat(summary["generated_at"]) <= now or now - end > timedelta(hours=6):
        raise ValueError("Stale or future Gmail snapshot. Retrieve all 14 days again.")
    return summary, papers


def prior_reports(project):
    for path in sorted((project / "reader_out").glob("weekly-*/manifest.json")):
        data = load(path)
        if data.get("complete") is True:
            yield data


def prepare(project, folder):
    now = datetime.now().astimezone()
    summary, papers = read_window(folder, now)
    counts = summary["source_counts"]
    config = load(project / "profiles/research_questions.json")
    kb = project / "knowledge_base"
    feedback = load(kb / "feedback.json") if (kb / "feedback.json").exists() else {}
    previous = list(prior_reports(project))
    previews = [load(path) for path in (project / "reader_out").glob("preview-*/manifest.json")]
    shown = {p["id"] for m in previous + previews for p in m["items"]}
    slate, history, signature = shortlist(papers, config, feedback, now.date(), shown)
    paths = {k: Path(config[k]).expanduser() if config.get(k) else None for k in ("zotero_path", "obsidian_dir")}
    index = context.LiteratureContext.load(library_path=kb / "library.json",
                                           exclude_ids={p["id"] for p in papers if p["is_new"]}, **paths)
    for candidate in slate:
        candidate["context"] = index.lookup(candidate)
        # Expose availability only. A cache is not proof that a claim was checked.
        fulltext = kb / "full_text" / (candidate["id"] + ".txt")
        candidate["local_text"] = str(fulltext) if fulltext.is_file() else None
    due = []
    for pid, record in feedback.get("papers", {}).items():
        until = record.get("defer_until")
        if not until or closed(record) or is_deferred(record, now.date()):
            continue
        if any(i["id"] == pid and i.get("due") == until for r in previous + previews for i in r["items"]):
            continue
        due.append({"id": pid, "title": record["title"], "url": record.get("url", ""),
                    "group": "reminder", "due": until})
    batch = {
        "report_id": folder.name + "-" + summary["window_papers_sha256"][:10],
        "sha256": summary["window_papers_sha256"], "complete": True,
        "window_start": counts["gmail_window_start"], "window_end": counts["gmail_window_end"],
        "history_profile": signature, "history": history, "reminders": due,
        "sources": summary.get("baseline_warnings", []) + index.source_notes + index.warnings,
    }
    batch["changes"] = context.compare_history(batch, previous)
    batch["month"] = context.aggregate_history(batch, previous)
    if (folder / "manifest.json").exists():
        raise ValueError("Published reports are immutable. Use a new run folder.")
    save(folder / "review_candidates.json", {"report_id": batch["report_id"], "candidates": slate})
    save(folder / "review_metadata.json", batch)
    return batch["report_id"], len(slate)


def choose(slate, decision):
    """Use only reviewed candidates, never accept free-form titles, links, or evidence upgrades."""
    if decision.get("report_id") != slate["report_id"] or not isinstance(decision.get("items"), list):
        raise ValueError("Review belongs to another run or lacks items")
    options = {p["id"]: p for p in slate["candidates"]}
    counts, result = Counter(), []
    for review in decision["items"]:
        group = review["group"]
        counts[group] += 1
        p = options.pop(review["id"], None)
        if not p or group not in GROUPS or counts[group] > GROUPS[group][1]:
            raise ValueError("Review outside slate, duplicate, or section over capacity")
        if group == "priority" and (not p["topics"] or p.get("skim_only")):
            raise ValueError("Priority needs a research question with supporting signals")
        if set(review) - {"id", "group", "why", "check", "checked"}:
            raise ValueError("Unsupported review field")
        if "checked" in review:
            # The reviewer supplies a locator only after opening the source.
            # A matching link alone never promotes an article to citation-ready.
            checked = review["checked"]
            if not isinstance(checked, dict) or set(checked) != {"url", "locator"}:
                raise ValueError("A checked passage requires its URL and location")
            url = checked["url"]
            if (not isinstance(url, str) or not url.startswith("https://") or any(ch in url for ch in "<>\\ \r\n")
                    or not isinstance(checked["locator"], str) or not checked["locator"].strip()
                    or (url != p["url"] and not (p.get("doi") and coverage.record_doi({"url": url}) == p["doi"]
                            and urlsplit(url).hostname in {"doi.org", urlsplit(p["url"]).hostname}))):
                raise ValueError("Source does not identify candidate paper")
        for field in ("why", "check"):
            if not isinstance(review.get(field), str) or not review[field].strip():
                raise ValueError("Write a paper-specific reason and verification step")
        result.append({**p, **review})
    return sorted(result, key=lambda r: list(GROUPS).index(r["group"]))


def plain(s):
    return re.sub(r"([\\\[\]*_$<>])", r"\\\1", " ".join(str(s).split()))


def link(p):
    title = plain(p["title"])
    url = p.get("url") or ""
    if p.get("doi"):
        url = "https://doi.org/" + p["doi"]
    elif url.startswith("https://scholar.google.") and "cluster=" in url:
        cluster = re.search(r"[?&]cluster=(\d+)", url)
        if cluster:
            url = "https://scholar.google.com/scholar?cluster=" + cluster.group(1)
    if not re.match(r"^https?://[^/\s]+", url) or any(c in url for c in "<>\r\n"):
        return title
    return f"[{title}](<{url}>)"


def render(batch, summary):
    c = summary["source_counts"]
    lines = [f"# 科研阅读周报 · {batch['window_end'][:10]}", "",
             plain(batch["lead"]), ""]
    for group, (heading, _) in {**GROUPS, "reminder": ("到期重读 · 不计入本次新增", 0)}.items():
        rows = [r for r in batch["items"] if r["group"] == group]
        if not rows and group != "priority":
            continue
        lines.extend([f"## {heading}", ""])
        if not rows:
            lines.extend(["本期没有足够依据列为优先阅读的论文。", ""])
        for p in rows:
            label = f"**{p['number']:02d}**　{link(p)}"
            if group == "reminder":
                lines.extend([label + f"　约定日期 {p['due']}", ""])
                continue
            status = "本地新增" if p["is_new"] else "此前已收录"
            evidence = "题录与邮件片段" if p["snippet"] else "仅题录"
            if p.get("checked"):
                checked = p["checked"]
                evidence = f"[已核对正文 · {plain(checked['locator'])}](<{checked['url']}>)"
            known = "、".join(p["context"]["known_in"])
            info = " · ".join(filter(None, [status, evidence, known and "本地匹配 " + known]))
            if group == "priority":
                lines.extend([label, "", f"{plain(p['authors_source'])}　|　{info}", "",
                              plain(p["why"]), "", f"**先核对**　{plain(p['check'])}", ""])
            else:
                lines.extend([label, "", f"{plain(p['authors_source'])}　|　{info}", "",
                              f"{plain(p['why'])} {plain(p['check'])}", ""])
            if group == "priority" and p["context"]["related"]:
                rel = p["context"]["related"][0]
                lines.extend([f"可对照 {plain(rel['source'])} 中的 *{plain(rel['title'])}*（按题名匹配）。", ""])
    lines.extend(["## 阅读反馈", "", f"本期编号 \x60{batch['report_id']}\x60", "", "可直接回复「第 1 篇留给面波项目，第 2 篇下周再看」。已读和暂缓都不会改变周报中同类论文的偏好权重。", "",
                  "## 订阅范围内的变化", "", *batch["changes"], "", *batch["month"], "",
                  "## 来源与核对", "",
                  f"- 简报生成于 {batch['published_at'][:19].replace('T', ' ')}（本机时间）。",
                  f"- {summary['source']}，窗口 \x60{batch['window_start']}\x60 至 \x60{batch['window_end']}\x60，生成于 \x60{summary['generated_at']}\x60。",
                  f"- 查询 \x60{c['gmail_query']}\x60，全量 {c['gmail_pages']} 页，无条数上限。匹配 {c['gmail_message_ids']} 封，读取 {c['gmail_raw_messages']} 封，失败 {c['gmail_failed']} 封。",
                  f"- DOI 优先，缺 DOI 时按规范化标题核对。去重 {len(batch['history'])} 篇，相对运行前本地记录新增 {summary['new_papers_before_state_filter']} 篇。",
                  "- 邮件片段可能截断。推荐说明是阅读判断，引用前须核对全文。历史变化仅描述订阅覆盖，待确认的订阅不计作已生效。",
                  *["- " + plain(s) for s in batch["sources"]],
                  "- [全部去重论文](window_papers.json) · [检索记录](summary.json) · [本期反馈清单](manifest.json)", ""])
    return "\n".join(lines)


def publish(folder, decision):
    summary, papers = read_window(folder, datetime.now().astimezone())
    batch = load(folder / "review_metadata.json")
    slate = load(folder / "review_candidates.json")
    if (batch["sha256"] != summary["window_papers_sha256"] or batch["report_id"] != slate["report_id"]
            or (folder / "manifest.json").exists()):
        raise ValueError("Snapshot changed or report already published")
    choices = choose(slate, decision)
    originals = {p["id"]: p for p in papers}
    for p in choices:
        if any(p[k] != originals[p["id"]].get(k, "") for k in ("title", "snippet", "authors_source", "url", "is_new")):
            raise ValueError("Candidate differs from source")
    if not isinstance(decision.get("lead"), str) or not decision["lead"].strip():
        raise ValueError("Brief needs an evidence-bounded lead")
    batch["lead"] = decision["lead"]
    batch["items"] = [dict(p, number=n) for n, p in enumerate(choices + batch.pop("reminders"), 1)]
    batch["published_at"] = datetime.now().astimezone().isoformat()
    report = folder / "digest_zh.md"
    report.write_text(render(batch, summary), encoding="utf-8")
    save(folder / "manifest.json", batch)
    return report


def capture(project, folder):
    """Use the configured local reader. A failed probe or run must never reuse daily/."""
    if folder.exists():
        raise ValueError("Use a new folder for each retrieval")
    started = datetime.now().astimezone().replace(microsecond=0)
    daily = project / "reader_out" / "daily"
    root = Path(__file__).resolve().parents[1]
    # Generated project launchers prefer a checkout and fall back to the
    # installed module. Use the interpreter that started this command.
    script = root / "scripts" / "scholar_reader.py"
    env = dict(os.environ, SOURCE="gmail", MODE="daily", GMAIL_LIMIT="0", GMAIL_QUERY="",
               SINCE_DAYS="14", SCHOLAR_ALERT_REQUIRE_COMPLETE="1", OUT_DIR=str(daily),
               PROJECT_DIR=str(project), PROJECT_ENV=str(project / "reader.env"),
               PROFILE_PATH=str(project / "profiles/research_profile.json"),
               KB_DIR=str(project / "knowledge_base"), SKILL_SCRIPT=str(script),
               SKILL_MODULE="scholar_alert_reader", PYTHON_BIN=sys.executable,
               OPEN_REVIEW_WORKSPACE="0")

    def run(script, *args):
        subprocess.run([str(project / script), *args], cwd=project, env=env, check=True)
    run("source_check.sh", "--source", "gmail", "--live", "--strict", "--output", str(project / "SOURCE_CHECK.md"))
    run("run_reader.sh")
    summary, _ = read_window(daily, datetime.now().astimezone())
    if datetime.fromisoformat(summary["source_counts"]["gmail_window_end"]) < started:
        raise ValueError("The local run did not produce a fresh window")
    folder.mkdir(parents=True)
    for name in ("window_papers.json", "summary.json"):
        shutil.copyfile(daily / name, folder / name)
    try:
        run("weekly_reader.sh")
    except subprocess.CalledProcessError:
        print("Library synthesis failed. Gmail coverage is independent.", file=sys.stderr)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Prepare and curate research-question briefs from complete Gmail windows.")
    parser.add_argument("--project", type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("init-questions", help="Copy the example into an existing project without overwriting preferences")
    for cmd in ("capture", "connector", "prepare", "publish", "feedback"):
        sub = commands.add_parser(cmd)
        sub.add_argument("run", help="A single run name under PROJECT/reader_out")
        if cmd in {"publish", "feedback"}:
            sub.add_argument("input", help="JSON file or - for stdin")
        if cmd == "feedback":
            sub.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    project = args.project.expanduser().resolve()
    if args.cmd == "init-questions":
        path = project / "profiles/research_questions.json"
        if not path.parent.is_dir():
            parser.error("Initialize a project first")
        example = Path(__file__).parent / "resources/examples/research_questions.json"
        try:
            with path.open("xb") as stream:
                stream.write(example.read_bytes())
        except FileExistsError:
            parser.error(f"Keeping existing questions at {path}")
        print(path)
        return
    folder = project / "reader_out" / args.run
    if not args.run or folder.name != args.run or args.run in {".", ".."} or folder.is_symlink():
        parser.error("Invalid run name")
    if args.cmd in {"capture", "connector", "prepare"}:
        config_path = project / "profiles" / "research_questions.json"
        if not config_path.is_file():
            parser.error(f"Missing {config_path}. Start with examples/research_questions.json.")
        # Catch invalid question settings before any stateful daily run.
        config = load(config_path)
        if not isinstance(config, dict) or not isinstance(config.get("questions"), list):
            parser.error("Research questions must be a list")
        for section in [config, *config["questions"]]:
            if not isinstance(section, dict):
                parser.error("Invalid question")
            for field in ("challenge", "explore", "anchors", "signals", "requires", "focus"):
                values = section.get(field, [])
                if not isinstance(values, list) or any(not isinstance(t, str) or not t.strip() for t in values):
                    parser.error(f"{field} must be an array of terms")
        shortlist([], config, {}, date.today(), set())
        for question in config["questions"]:
            if any(not question.get(field) for field in ("name", "question", "check", "anchors", "signals")):
                parser.error("Each question needs a name, question, check, anchors and signals")
            if not isinstance(question.get("priority"), int):
                parser.error("Each question needs an integer priority")
    if args.cmd == "capture":
        capture(project, folder)
    elif args.cmd == "connector":
        import_connector(project, folder, sys.stdin)
    if args.cmd in {"capture", "connector", "prepare"}:
        report, n = prepare(project, folder)
        print(f"{report} · {n} candidates · {folder / 'review_candidates.json'}")
    else:
        payload = json.load(sys.stdin) if args.input == "-" else load(Path(args.input))
        if args.cmd == "publish":
            print(publish(folder, payload))
        else:
            result = process_feedback(project / "knowledge_base", load(folder / "manifest.json"),
                                      payload, apply=args.apply)
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
