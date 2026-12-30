#!/usr/bin/env python3
"""Read only scheduling metadata from the two existing long-form ledgers."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from context_evidence import sha256_bytes, source_path

# Keep plot deadlines independent of what the reader has actually seen.
PLOT = "plot-threads.md"
READER = "reader-ledger.md"
DEADLINES = {
    PLOT: {"最晚再出現": "revisit", "預計回收": "payoff"},
    READER: {"最晚回應": "answer"},
}
OPEN = {PLOT: {"seeded", "active", "complicated"}, READER: {"seeded", "active"}}
CLOSED = {PLOT: {"resolved", "dropped"}, READER: {"confirmed", "reversed", "resolved", "retired"}}
TIMING = ("overdue", "due", "in_window", "next")
CHAPTER = re.compile(r"(?:(?:chapter|ch)[-_ ]?)?([0-9]{1,6})|第\s*([0-9]{1,6})\s*章", re.I)
MAX_RESULTS = 100
MAX_LEDGER_BYTES = 8 * 1024 * 1024


def chapter_number(text):
    match = CHAPTER.fullmatch(text.strip())
    if match:
        return int(match[1] or match[2]) or None
    return None


def window(text):
    number = chapter_number(text)
    if number:
        return number, number
    # A hyphen in chapter-012 is part of the identifier, not a range.
    text = re.sub(r"(?i)\b(?:chapter|ch)[-_ ]?(?=[0-9])", "", text)
    match = re.fullmatch(r"第?\s*([0-9]{1,6})\s*(?:章\s*)?(?:[-–—~～至]|\.{2})\s*第?\s*([0-9]{1,6})\s*章?", text)
    if match and 0 < int(match[1]) <= int(match[2]):
        return int(match[1]), int(match[2])
    return None


def cells(line):
    # Split only the project's pipe tables. An escaped pipe in prose is data.
    row = line.strip()
    if row.startswith("|"):
        row = row[1:].removesuffix("|")
    return [part.strip() for part in re.split(r"(?<!\\)\|", row)]


def ledger_rows(text, name):
    required = {"ID", "狀態", *DEADLINES[name]}
    required.update(("首次埋設", "最近推進") if name == PLOT else ("最近重提",))
    lines = text.splitlines()
    rows = []
    found = False
    fence = None
    table_end = 0
    for i, line in enumerate(lines):
        if i < table_end:
            continue
        # The close must match the marker and full opening length, and
        # carry no info string (CommonMark). Keep the existing conservative
        # treatment of indented fence-like examples in the ledger format.
        marker = re.fullmatch(r"[ \t]*(`{3,}|~{3,})(.*)", line)
        if fence is not None:
            if (marker and marker[1][0] == fence[0]
                    and len(marker[1]) >= len(fence)
                    and not marker[2].strip(" \t")):
                fence = None
            continue
        if marker:
            fence = marker[1]
            continue
        line = line.strip()
        if "|" not in line or i + 1 >= len(lines):
            continue
        header = ["狀態" if x == "當前狀態" else x for x in cells(line)]
        if not required.issubset(header):
            continue
        separator = cells(lines[i + 1])
        if (len(set(header)) != len(header) or len(header) != len(separator)
                or not all(re.fullmatch(r":?-+:?", x) for x in separator)):
            raise ValueError("unsupported table")
        found = True
        for pos in range(i + 2, len(lines)):
            if "|" not in lines[pos] or lines[pos].lstrip().startswith(("#", "```", "~~~")):
                break
            table_end = pos + 1
            values = cells(lines[pos])
            if any(values):
                rows.append((pos + 1, dict(zip(header, values)) if len(header) == len(values) else {}))
    if not found:
        raise ValueError("missing table")
    return rows


def serial_brief(root: Path, chapter: str) -> dict:
    """Report ledger dates, never prose, inferred payoffs or canonical changes."""
    target = chapter_number(chapter)
    items, manual = [], []
    report = {"schema": "minis.serial-brief.v1", "chapter": target,
              "layer": "EDITORIAL_DIAGNOSIS", "blocks_commit": False, "sources": [],
              "items": items, "manual": manual, "items_omitted": 0, "manual_omitted": 0,
              "coverage": "unmapped_chapter"}
    if target is None:
        return report
    for name, deadlines in DEADLINES.items():
        try:
            path = source_path(root, name)
            with path.open("rb") as stream:
                raw = stream.read(MAX_LEDGER_BYTES + 1)
            if len(raw) > MAX_LEDGER_BYTES:
                raise ValueError("ledger too large")
            text = raw.decode("utf-8-sig")
        except (OSError, ValueError) as exc:
            reason = "missing" if isinstance(exc, FileNotFoundError) else "unreadable"
            manual.append({"file": name, "reason": reason})
            continue
        try:
            rows = ledger_rows(text, name)
        except ValueError:
            manual.append({"file": name, "reason": "unsupported_table"})
            continue
        report["sources"].append({"file": name, "sha256": sha256_bytes(raw), "rows": len(rows)})
        seen = Counter(row.get("ID") for _, row in rows)
        for line, row in rows:
            loc = {"file": name, "line": line}
            ident = row.get("ID", "")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", ident):
                manual.append({**loc, "reason": "invalid_row"})
                continue
            loc["id"] = ident
            if seen[ident] != 1:
                manual.append({**loc, "reason": "duplicate_id"})
                continue
            status = row["狀態"].casefold()
            if status in CLOSED[name]:
                continue
            if status not in OPEN[name]:
                manual.append({**loc, "reason": "unknown_status"})
                continue
            last_text = row["最近推進" if name == PLOT else "最近重提"]
            last = chapter_number(last_text)
            first_text = row.get("首次埋設", "")
            first = chapter_number(first_text)
            if (first_text and first is None) or (last_text and last is None):
                manual.append({**loc, "reason": "invalid_progress"})
                continue
            if (last and last > target) or (first and first > target):
                manual.append({**loc, "reason": "future_progress"})
                continue
            if first and last and last < first:
                manual.append({**loc, "reason": "inconsistent_progress"})
                continue
            if not any(row[key] for key in deadlines):
                manual.append({**loc, "reason": "no_deadline"})
                continue
            for key, action in deadlines.items():
                if not row[key]:
                    continue
                dates = window(row[key])
                if not dates or (first and dates[1] < first):
                    manual.append({**loc, "action": action, "reason": "invalid_window"})
                    continue
                start, end = dates
                # A reminder can satisfy a reappearance, never a payoff or answer.
                if action == "revisit" and last and last >= start:
                    continue
                if start > target + 1:
                    continue
                timing = ("overdue" if end < target else "due" if end == target
                          else "in_window" if start <= target else "next")
                items.append({**loc, "action": action, "start": start, "end": end,
                              "last": last, "timing": timing})
    items.sort(key=lambda item: (TIMING.index(item["timing"]), item["end"]))
    report["coverage"] = ("unavailable" if not report["sources"] else "partial" if manual
                          else "empty" if not any(s["rows"] for s in report["sources"]) else "complete")
    for key in ("items", "manual"):
        report[key + "_omitted"] = max(0, len(report[key]) - MAX_RESULTS)
        del report[key][MAX_RESULTS:]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--chapter", required=True)
    args = parser.parse_args()
    if not args.root.is_dir() or not chapter_number(args.chapter):
        parser.error("expected a project directory and a chapter number (e.g. chapter-003)")
    report = serial_brief(args.root.resolve(), args.chapter)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if report["coverage"] == "unavailable" else 0


if __name__ == "__main__":
    raise SystemExit(main())
