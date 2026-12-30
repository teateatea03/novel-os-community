"""Synthetic serial planning checks. Never read a real manuscript."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from serial_brief import serial_brief

HERE = Path(__file__).parent
PLOT = """# 合成測試
| ID | 線索／承諾 | 首次埋設 | 最近推進 | 狀態 | 最晚再出現 | 預計回收 |
|---|---|---|---|---|---|---|
"""
READER = (HERE.parent / "templates/reader-ledger.md").read_text(encoding="utf-8")


class SerialBriefTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.write()

    def write(self, plots="", readers=""):
        (self.root / "plot-threads.md").write_text(PLOT + plots, encoding="utf-8")
        header, rest = READER.split("\n\n狀態", 1)
        (self.root / "reader-ledger.md").write_text(
            header + "\n" + readers + "\n\n狀態" + rest, encoding="utf-8")

    def test_distinct_deadlines_and_reader_question_across_a_hundred_chapters(self):
        self.write(
            "| F3 | PRIVATE\\|note | 3 | 17 | Active | 第98章 | 99–100 |\n"
            "| F5 | PRIVATE | 5 | 8 | Complicated | 101 | 120 |\n"
            "| F7 | PRIVATE | 7 | 8 | Resolved | 9 | 10 |\n"
            "| F8 | PRIVATE | 8 | 9 | Dropped | 9 | 10 |\n",
            "| R3 | PRIVATE | | | | 3 | 第100章 | chapter-100 | Active |\n"
            "| R5 | PRIVATE | | | | 4 | 88 | 90 | Resolved |\n")
        brief = serial_brief(self.root, "chapter-100")
        self.assertEqual(brief["coverage"], "complete")
        self.assertEqual([(r["id"], r["action"], r["timing"]) for r in brief["items"]], [
            ("F3", "revisit", "overdue"), ("F3", "payoff", "due"),
            ("R3", "answer", "due"), ("F5", "revisit", "next")])
        self.assertEqual(brief["items"][0]["line"], 4)
        self.assertNotIn("PRIVATE", json.dumps(brief))
        self.assertFalse(brief["blocks_commit"])

    def test_window_revisit_does_not_resolve_payoff_or_reader_question(self):
        self.write("| S1 | key | 2 | 7 | Seeded | ch07 | 第8至10章 |\n",
                   "| S1 | key | | | | 2 | 8 | 9 | Active |\n")
        brief = serial_brief(self.root, "ch08")
        self.assertEqual([(r["action"], r["timing"]) for r in brief["items"]],
                         [("payoff", "in_window"), ("answer", "next")])
        self.assertEqual(serial_brief(self.root, "第11章")["items"][0]["timing"], "overdue")
        self.write("| S1 | key | 2 | 8 | Active | 15 | 18 |\n")
        self.assertEqual(serial_brief(self.root, "9")["items"], [])

    def test_unknowns_and_duplicates_require_review_without_guessing(self):
        self.write("| F1 | note | 1 | 2 | Active | 3 | 4 |\n"
                   "| F1 | note | 1 | 2 | Resolved | 3 | 4 |\n"
                   "| F2 | note | 2 | 3 | Active | 卷末 | 10-8 |\n"
                   "| F3 | note | 2 | 3 | Planned | 6 | 8 |\n"
                   "| F4 | note | 2 | 3 | Active | | |\n"
                   "| F5 | broken | 2 | 3 | Active | 6 |\n"
                   "| F6 | note | 2 | 12 | Active | 4 | 5 |\n")
        report = serial_brief(self.root, "chapter-009")
        self.assertEqual(report["coverage"], "partial")
        self.assertFalse(report["items"])
        self.assertEqual({r["reason"] for r in report["manual"]},
                         {"duplicate_id", "invalid_window", "unknown_status", "no_deadline",
                          "invalid_row", "future_progress"})
        self.assertEqual(serial_brief(self.root, "interlude")["coverage"], "unmapped_chapter")

    def test_empty_invalid_and_unreadable_sources_are_distinct(self):
        self.assertEqual(serial_brief(self.root, "1")["coverage"], "empty")
        (self.root / "reader-ledger.md").write_bytes(b"secret\xff")
        (self.root / "plot-threads.md").write_text("| ID | other |\n|---|---|\n", encoding="utf-8")
        brief = serial_brief(self.root, "1")
        self.assertEqual(brief["coverage"], "unavailable")
        self.assertEqual({r["reason"] for r in brief["manual"]}, {"unsupported_table", "unreadable"})
        self.assertNotIn("secret", json.dumps(brief))
        (self.root / "plot-threads.md").unlink()
        self.assertIn("missing", {r["reason"] for r in serial_brief(self.root, "1")["manual"]})

    def test_formatted_notes_predictions_and_fenced_examples_are_not_live_threads(self):
        self.write("F1|PRIVATE|1|2|Active|chapter-003..chapter-005|\n"
                   "|F2|PRIVATE|1|2|Active|4||\n"
                   "\n## Other\n| 預測 ID | 狀態 |\n|---|---|\n| F1 | Active |\n"
                   "\n```text\n" + PLOT + "| F3 | example | 1 | 1 | Active | 4 | 5 |\n```\n")
        result = serial_brief(self.root, "4")
        self.assertEqual(result["coverage"], "complete")
        self.assertEqual([(r["id"], r["timing"]) for r in result["items"]],
                         [("F2", "due"), ("F1", "in_window")])

    def test_only_matching_full_length_bare_fence_closes_example(self):
        live = "| LIVE | synthetic | 1 | 1 | Active | 3 | 4 |\n"
        example = "| EXAMPLE | synthetic | 1 | 1 | Active | 3 | 4 |\n"
        for opening, not_closers, closing in (
            ("````markdown", "```text\n````text\n~~~", "`````"),
            ("~~~~markdown", "~~~\n~~~~text\n```", "  ~~~~  "),
        ):
            with self.subTest(opening=opening):
                (self.root / "plot-threads.md").write_text(
                    opening + "\n" + not_closers + "\n" + PLOT + example
                    + closing + "\n\n" + PLOT + live, encoding="utf-8")
                report = serial_brief(self.root, "4")
                self.assertEqual(report["coverage"], "complete")
                self.assertEqual(report["sources"][0]["rows"], 1)
                self.assertEqual([(i["id"], i["action"]) for i in report["items"]],
                                 [("LIVE", "revisit"), ("LIVE", "payoff")])
                self.assertEqual(report["sources"][0]["file"], "plot-threads.md")

    def test_indented_examples_remain_excluded(self):
        example = PLOT + "| EXAMPLE | synthetic | 1 | 1 | Active | 3 | 4 |\n"
        live = PLOT + "| LIVE | synthetic | 1 | 1 | Active | 3 | 4 |\n"
        for indent in ("    ", "\t"):
            with self.subTest(indent=repr(indent)):
                fenced = "\n".join(indent + line for line in (
                    "````markdown\n```text\n" + example + "````").splitlines())
                (self.root / "plot-threads.md").write_text(
                    fenced + "\n\n" + live, encoding="utf-8")
                result = serial_brief(self.root, "4")
                self.assertEqual(result["coverage"], "complete")
                self.assertEqual(result["sources"][0]["rows"], 1)
                self.assertEqual([i["id"] for i in result["items"]], ["LIVE", "LIVE"])

    def test_partial_reporting_for_invalid_progress_and_large_ledgers(self):
        self.write("| FA | note | 4 | 2 | Active | 6 | 10 |\n"
                   "| FB | note | 2 | 章末 | Active | 6 | 10 |\n"
                   + "".join(f"| F{i} | note | 1 | 2 | Active | 6 | 10 |\n" for i in range(110)))
        result = serial_brief(self.root, "10")
        self.assertEqual(result["coverage"], "partial")
        self.assertEqual([r["reason"] for r in result["manual"]],
                         ["inconsistent_progress", "invalid_progress"])
        self.assertEqual((len(result["items"]), result["items_omitted"]), (100, 120))
        self.assertTrue(all(r["timing"] == "overdue" for r in result["items"]))

    def test_reader_closures_and_deliberate_deferral_are_not_overdue(self):
        self.write("| F1 | note | 2 | 4 | Active | 12 | 13 |\n",
                   "".join(f"| R{i} | note | | | | 2 | 3 | 4 | {state} |\n"
                           for i, state in enumerate(("Confirmed", "Reversed", "Resolved", "Retired"))))
        result = serial_brief(self.root, "10")
        self.assertEqual(result["coverage"], "complete")
        self.assertEqual(result["items"], [])

    def test_gate_is_advisory_and_never_changes_source_ledgers(self):
        self.write("| F1 | PRIVATE | 1 | 2 | Active | 3 | 5 |\n",
                   "| R1 | PRIVATE | | | | 2 | 4 | 5 | Active |\n")
        for f in ("timeline.md", "current-state.md", "knowledge-matrix.md"):
            (self.root / f).write_text("# Synthetic\n", encoding="utf-8")
        (self.root / "chapters").mkdir()
        (self.root / "chapters/chapter-005.md").write_text(
            "她把鑰匙還給了失主。\n「下次，別把線繫得這麼緊。」", encoding="utf-8")
        before = {p: p.read_bytes() for p in self.root.rglob("*.md")}
        run = subprocess.run([sys.executable, str(HERE / "chapter_gate.py"), "--root", str(self.root),
                              "--chapter", "chapter-005"], capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        gate = json.loads((self.root / "gates/chapter-005-gate.json").read_text(encoding="utf-8"))
        self.assertTrue(gate["may_commit"])
        self.assertEqual(gate["status"], "WARN")
        issues = [i for i in gate["issues"] if i["code"].startswith("SERIAL_")]
        self.assertEqual(len(issues), 3)
        self.assertTrue(all(i["layer"] == "EDITORIAL_DIAGNOSIS" and not i["blocks_commit"]
                            and i["severity"] == "P2" for i in issues))
        self.assertNotIn("PRIVATE", json.dumps(gate))
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*.md")})


if __name__ == "__main__":
    unittest.main()
