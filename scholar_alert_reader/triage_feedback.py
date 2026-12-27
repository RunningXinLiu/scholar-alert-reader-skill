"""Apply explicit, report-scoped reading decisions to the private feedback store."""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from . import core

Row = dict[str, Any]
_ACTION_KEYS = {"status", "reading_status", "similar", "projects", "tags", "note", "defer_until"}


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be non-empty text")
    return value.strip()


def _array(value: Any, name: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return value


def _date(value: Any) -> date:
    parsed = date.fromisoformat(_text(value, "date"))
    if value != parsed.isoformat():
        raise ValueError("Use YYYY-MM-DD dates")
    return parsed


def is_deferred(record: Row, today: date | None = None) -> bool:
    """A paper becomes eligible again on the indicated local date."""
    until = record.get("defer_until")
    return until is not None and _date(until) > (today or date.today())


def active_preferences(feedback: Row, today: date | None = None) -> list[Row]:
    """Temporary preferences take precedence without erasing the long-term setting."""
    current: dict[str, Row] = {}
    for item in _array(feedback.get("topic_preferences", []), "topic_preferences"):
        if not isinstance(item, dict) or item.get("direction") not in ("more", "less"):
            raise ValueError("Invalid stored topic preference")
        term = _text(item.get("term"), "term").casefold()
        until = item.get("until")
        if until is None:
            current.setdefault(term, item)
        elif _date(until) > (today or date.today()):
            current[term] = item
    return list(current.values())


def _update_preferences(feedback: Row, changes: list, today: date) -> None:
    prefs = feedback.setdefault("topic_preferences", [])
    active_preferences(feedback, today)  # Fail closed on a malformed store.
    seen = set()
    for change in changes:
        if not isinstance(change, dict) or change.keys() - {"term", "direction", "until"}:
            raise ValueError("Invalid topic preference fields")
        term = _text(change.get("term"), "term")
        key = term.casefold()
        direction, until = change.get("direction"), change.get("until")
        if key in seen or direction not in ("more", "less", "clear"):
            raise ValueError(f"Duplicate or invalid topic preference for {term}")
        if until is not None and (direction == "clear" or _date(until) <= today):
            raise ValueError("Temporary preferences require a future expiry date")
        seen.add(key)
        # Keep the other duration, so a temporary exception can expire naturally.
        prefs[:] = [
            p for p in prefs
            if p["term"].strip().casefold() != key
            or (direction != "clear" and (p.get("until") is None) != (until is None))
        ]
        if direction != "clear":
            prefs.append({"term": term, "direction": direction, "until": until})


def _resolve(manifest: Row, actions: list) -> list[tuple[Row, Row]]:
    by_id, by_number = {}, {}
    for item in _array(manifest.get("items"), "manifest.items"):
        if not isinstance(item, dict):
            raise ValueError("Invalid manifest item")
        pid = _text(item.get("id"), "id")
        number = item.get("number")
        _text(item.get("title"), "title")
        if type(number) is not int or number <= 0 or pid != item["id"] or not isinstance(item.get("url", ""), str):
            raise ValueError("Invalid paper number, id or URL in manifest")
        if number in by_number or pid in by_id:
            raise ValueError("Ambiguous manifest paper number or id")
        by_id[pid] = by_number[number] = item
    resolved = []
    seen = set()
    for action in actions:
        if not isinstance(action, dict) or action.keys() - _ACTION_KEYS - {"number", "id"}:
            raise ValueError("Invalid feedback action fields")
        if not action.keys() & _ACTION_KEYS:
            raise ValueError("Missing feedback fields")
        if "number" in action and type(action["number"]) is not int:
            raise ValueError("Expected a paper number")
        if "id" in action and not isinstance(action["id"], str):
            raise ValueError("Expected a paper id")
        item = by_number.get(action["number"]) if "number" in action else by_id.get(action.get("id"))
        if not item or action.get("id", item["id"]) != item["id"] or item["id"] in seen:
            raise ValueError("Unknown, mismatched or repeated paper reference")
        seen.add(item["id"])
        resolved.append((item, action))
    return resolved


def _record(feedback: Row, item: Row, action: Row, today: date) -> None:
    pid = item["id"]
    existing = feedback["papers"].get(pid, {})
    if (not isinstance(existing, dict) or existing.get("id", pid) != pid
            or not isinstance(existing.get("signals", {}), dict)):
        raise ValueError(f"Invalid stored feedback for {pid}")
    if "status" in action and action["status"] not in ("interested", "archive", "neutral"):
        raise ValueError("Unknown paper status")
    if "reading_status" in action and _text(action["reading_status"], "reading_status") not in core.READING_STATUSES:
        raise ValueError("Unknown reading status")
    similar = action.get("similar")
    if "similar" in action and similar not in ("more", "less", "clear"):
        raise ValueError("Unknown learning signal")
    paper = core.Paper(
        id=pid, title=item["title"], url=item.get("url") or existing.get("url", ""),
        authors_source="", snippet="", scholar_url="", first_seen="", last_seen="", alerts=[], occurrences=1,
    )
    core.update_paper_feedback(feedback, paper, action.get("status"), similar == "more", similar == "less", None)
    record = feedback["papers"][pid]
    if similar == "clear":
        record["signals"].update(more_like_this=False, less_like_this=False)
    if "reading_status" in action:
        record["reading_status"] = action["reading_status"].strip()
    if "defer_until" in action:
        until = action["defer_until"]
        if until is None:
            record.pop("defer_until", None)
        elif _date(until) <= today:
            raise ValueError("defer_until must be a future date or null")
        else:
            record["defer_until"] = until
    for name, field in (("tags", "labels"), ("projects", "projects")):
        if name in action:
            values = _array(action[name], name)
            if not values:
                raise ValueError(f"{name} requires at least one value")
            target = _array(record.setdefault(field, []), field)
            for value in values:
                label = _text(value, name)
                if label not in target:
                    target.append(label)
    if "note" in action:
        note = _text(action["note"], "note")
        previous = record.get("note", "")
        if not isinstance(previous, str) or len(note.splitlines()) != 1:
            raise ValueError("Append one note line per action")
        if note not in previous.splitlines():
            record["note"] = f"{previous}\n{note}" if previous else note


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _commit(path: Path, feedback: Row, original: bytes | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    feedback["updated_at"] = datetime.now().isoformat(timespec="seconds")
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        core.save_json(temporary, feedback)
        if _read(path) != original:
            raise ValueError("Feedback changed during processing. Preview again.")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def process_feedback(
    kb_dir: Path, manifest: Row, batch: Row, *, apply: bool = False, today: date | None = None,
) -> Row:
    """Validate the entire batch in memory and write once, only on explicit apply."""
    today = today or date.today()
    if not isinstance(batch, dict) or batch.keys() - {"report_id", "actions", "topic_preferences"}:
        raise ValueError("Invalid feedback batch fields")
    report_id = _text(batch.get("report_id"), "report_id")
    if not isinstance(manifest, dict) or manifest.get("report_id") != report_id or report_id != batch["report_id"]:
        raise ValueError("Feedback report_id does not match the manifest")
    resolved = _resolve(manifest, _array(batch.get("actions", []), "actions"))
    changes = _array(batch.get("topic_preferences", []), "topic_preferences")
    if not resolved and not changes:
        raise ValueError("Empty feedback batch")
    path = Path(kb_dir) / "feedback.json"
    original = _read(path)
    # The legacy loader silently returns an empty store on parse errors. Never
    # replace a possibly recoverable file with just this batch.
    feedback = json.loads(original) if original is not None else core.empty_feedback()
    if (not isinstance(feedback, dict) or not isinstance(feedback.get("papers"), dict)
            or feedback.get("version", core.FEEDBACK_VERSION) != core.FEEDBACK_VERSION):
        raise ValueError("Invalid or unsupported feedback store")
    preview = []
    for item, action in resolved:
        _record(feedback, item, action, today)
        preview.append({**action, "number": item["number"], "id": item["id"], "title": item["title"]})
    if changes:
        _update_preferences(feedback, changes, today)
    preferences = active_preferences(feedback, today)
    if apply is True:
        _commit(path, feedback, original)
    return {"report_id": report_id, "applied": apply is True, "actions": preview,
            "topic_preferences": changes, "active_preferences": preferences}
