from __future__ import annotations
import json, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import patch
import xml.etree.ElementTree as ET
from .author_resume import build_resume_card, load_project_adapter
from .manuscript_export import export_manuscript
from .production import ProjectRuntimeAdapter
from .production_projections import refresh_production_projections
from .scene_studio import list_scenes, inspect_scene_file, save_scene_draft, diff_scene_draft, accept_scene_draft, write_workbench_projection, studio_status
from .state import empty_state

class AuthorDeskTests(unittest.TestCase):
    def adapter(self, root, *, frozen=False):
        a = ProjectRuntimeAdapter(root, "desk", "s")
        a.initialize(empty_state("desk", "s"), baseline_id="b", provenance={"shadow": True}, migration_authorized=True)
        Path(root, "project.json").write_text(json.dumps({
            "project_id": "desk", "title": "Desk",
            "interactive_runtime": {"session_id": "s", "branch": "main"},
        }))
        (Path(root) / "interactive" / "scenes").mkdir(parents=True, exist_ok=True)
        (Path(root) / "interactive" / "scenes" / "T0001.md").write_text("# 第一場\n她想要開門，可是門被卡住。於是她只好停住。\n")
        if frozen:
            Path(root, "PROJECT-FROZEN.json").write_text(json.dumps({
                "status": "FROZEN", "reason": "pause",
                "resume_condition": "explicit resume",
                "freeze_scope": {"canonical_head": "T0001"},
            }))
        return a

    def test_resume_card_reports_freeze_without_writing_canon(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td, frozen=True)
            before = a.store.load_state()["state_hash"]
            card = build_resume_card(a)
            self.assertTrue(card["frozen"])
            self.assertFalse(card["canon_write"])
            self.assertIn("凍結", card["next_action"])
            self.assertEqual(a.store.load_state()["state_hash"], before)

    def test_load_project_adapter_uses_project_json(self):
        with tempfile.TemporaryDirectory() as td:
            self.adapter(td)
            loaded = load_project_adapter(td)
            self.assertEqual(loaded.project_id, "desk")
            self.assertEqual(loaded.session_id, "s")

    def test_load_project_adapter_prefers_live_runtime_namespace(self):
        with tempfile.TemporaryDirectory() as td:
            from .longform import initialize_longform_production
            initialize_longform_production(td, "desk")
            Path(td, "project.json").write_text(json.dumps({
                "project_id": "desk",
                "interactive_runtime": {"session_id": "manuscript", "branch": "main", "namespace": "runtime"},
            }))
            loaded = load_project_adapter(td)
            self.assertEqual(loaded.namespace, "runtime")
            self.assertEqual(loaded.session_id, "manuscript")
            self.assertTrue((Path(td) / "runtime" / "sessions" / "manuscript" / "branches" / "main" / "state" / "current.json").is_file())

    def test_scene_studio_lists_and_inspects_without_commit(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td)
            listed = list_scenes(a)
            self.assertGreaterEqual(listed["count"], 1)
            inspected = inspect_scene_file(a, relative_path="interactive/scenes/T0001.md")
            self.assertEqual(inspected["scene_goals"]["status"] in {"PASS", "WARN", "FAIL"}, True)
            self.assertIn("narrative_qa", inspected)
            self.assertIn("scene_review", inspected)
            self.assertTrue(inspected["claims"]["machine_prescan_only"])
            self.assertFalse(inspected["claims"]["is_beta_reader"])
            self.assertFalse(inspected["blocks_commit"])

    def test_draft_diff_accept_does_not_rewrite_canon_scene(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td)
            refresh_production_projections(a)
            original = (Path(td) / "interactive" / "scenes" / "T0001.md").read_text()
            before = a.store.load_state()["state_hash"]
            drafted = save_scene_draft(a, relative_path="interactive/scenes/T0001.md",
                                       text=original + "她又試了一次門把。\n", actor_id="alice", note="retry")
            self.assertEqual(drafted["status"], "saved")
            self.assertTrue(drafted["changed"])
            self.assertIn("她又試了一次門把", drafted["diff"])
            self.assertFalse(drafted["canon_write"])
            self.assertEqual((Path(td) / "interactive" / "scenes" / "T0001.md").read_text(), original)
            diffed = diff_scene_draft(a, draft_id=drafted["draft_id"])
            self.assertFalse(diffed["stale_base"])
            accepted = accept_scene_draft(a, draft_id=drafted["draft_id"], author_id="author")
            self.assertIn(accepted["status"], {"accepted_sidecar", "accepted_pending_gates"})
            self.assertFalse(accepted["canon_write"])
            accepted_file = Path(td) / accepted["accepted_path"]
            self.assertTrue(accepted_file.is_file())
            self.assertEqual((Path(td) / "interactive" / "scenes" / "T0001.md").read_text(), original)
            self.assertEqual(a.store.load_state()["state_hash"], before)

    def test_frozen_project_blocks_draft_and_accept(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td, frozen=True)
            drafted = save_scene_draft(a, relative_path="interactive/scenes/T0001.md", text="x")
            self.assertEqual(drafted["status"], "blocked")
            self.assertEqual(drafted["reason"], "PROJECT_FROZEN")
            accepted = accept_scene_draft(a, draft_id="T0001")
            self.assertEqual(accepted["status"], "blocked")
            self.assertEqual(accepted["reason"], "PROJECT_FROZEN")

    def test_manuscript_export_writes_copy_only(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td)
            report = export_manuscript(a)
            md = Path(report["markdown_path"])
            epub = Path(report["epub_path"])
            self.assertTrue(md.is_file())
            self.assertTrue(epub.is_file())
            self.assertIn("第一場", md.read_text(encoding="utf-8"))
            self.assertTrue(zipfile.is_zipfile(epub))
            self.assertFalse(report["canon_write"])
            self.assertTrue((Path(td) / "interactive" / "scenes" / "T0001.md").is_file())

    def test_export_cli_uses_leading_title_once_in_epub(self):
        # Synthetic regression fixture only.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.adapter(root)
            scenes = root / "interactive" / "scenes"
            fixtures = {
                "T0001": "# 合成場景 & <門>\n\n一行正文。\n# 內文小節\n",
                "T0002": "沒有標題的第一行。\n第二行。\n",
                "T0003": "# 只有章名",
                "T0004": "先出現的正文。\n# 刻意放在後面的標題\n",
                "T0005": "#\t有定位字元的合成標題\n保留這行。",
                "T0006": "#\n沒有章名的合成正文。\n",
                "T0007": "# \t\n合成前段。\n# 真正的合成標題\n合成後段。\n",
                "T0008": "# \u3000合成全形空白標題\n另一段合成正文。",
            }
            sources = {}
            for scene_id, text in fixtures.items():
                path = scenes / f"{scene_id}.md"
                path.write_bytes(text.encode("utf-8"))
                sources[path] = path.read_bytes()

            result = subprocess.run(
                [sys.executable, "-m", "novel_judge.cli", "export-manuscript", str(root)],
                cwd=Path(__file__).resolve().parents[1],
                check=True, capture_output=True, encoding="utf-8",
            )
            report = json.loads(result.stdout)
            ns = {"x": "http://www.w3.org/1999/xhtml"}
            expected = [
                ("合成場景 & <門>", "\n一行正文。\n# 內文小節\n"),
                ("T0002", fixtures["T0002"]),
                ("只有章名", ""),
                ("刻意放在後面的標題", fixtures["T0004"]),
                ("有定位字元的合成標題", "保留這行。"),
                ("T0006", fixtures["T0006"]),
                ("真正的合成標題", fixtures["T0007"]),
                ("合成全形空白標題", "另一段合成正文。"),
            ]
            with zipfile.ZipFile(report["epub_path"]) as zf:
                for index, (title, expected_body) in enumerate(expected, start=1):
                    with self.subTest(title=title):
                        page = ET.fromstring(zf.read(f"OEBPS/text/doc{index:04d}.xhtml"))
                        self.assertEqual([h.text for h in page.findall("x:body/x:h1", ns)], [title])
                        body = "".join(page.find("x:body/x:p", ns).itertext())
                        self.assertEqual(body, expected_body)
                nav = ET.fromstring(zf.read("OEBPS/nav.xhtml"))
                self.assertEqual([a.text for a in nav.findall(".//x:a", ns)], [title for title, _ in expected])
            md = Path(report["markdown_path"]).read_text(encoding="utf-8")
            self.assertNotIn("\n# 合成場景", md)
            self.assertIn("\n# 內文小節\n", md)
            self.assertIn(fixtures["T0002"].rstrip(), md)
            self.assertIn(fixtures["T0004"].rstrip(), md)
            self.assertIn(fixtures["T0005"], md)
            self.assertIn("## 0006 · T0006\n\n#\n沒有章名的合成正文。", md)
            self.assertIn("## 0007 · 真正的合成標題\n\n合成前段。", md)
            self.assertIn("## 0008 · 合成全形空白標題\n\n另一段合成正文。", md)
            self.assertFalse(report["canon_write"])
            self.assertEqual({path: path.read_bytes() for path in sources}, sources)

    def test_epub_has_required_utc_modified_metadata(self):
        # Original synthetic fixture; agent-test, not author acceptance.
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td)
            root = Path(td)
            source = root / "interactive" / "scenes" / "T0001.md"
            before = source.read_bytes()
            meta = root / "project.json"
            data = json.loads(meta.read_text())
            data["title"] = 'Synthetic & <Clock>'
            meta.write_text(json.dumps(data), encoding="utf-8")
            stamp = datetime(2026, 10, 21, 2, 3, 4, 987654, tzinfo=timezone.utc)
            with patch("novel_judge.manuscript_export.datetime") as clock:
                clock.now.return_value = stamp
                report = export_manuscript(a)
                clock.now.assert_called_once_with(timezone.utc)
            self.assertEqual(report["generated_at"], "2026-10-21T02:03:04Z")
            with zipfile.ZipFile(report["epub_path"]) as zf:
                first = zf.infolist()[0]
                self.assertEqual(first.filename, "mimetype")
                self.assertEqual(first.compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
                opf = ET.fromstring(zf.read("OEBPS/content.opf"))
                ns = {"opf": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}
                modified = opf.findall("opf:metadata/opf:meta[@property='dcterms:modified']", ns)
                self.assertEqual(len(modified), 1)
                self.assertNotIn("refines", modified[0].attrib)
                self.assertEqual(modified[0].text, report["generated_at"])
                self.assertEqual(opf.find("opf:metadata/dc:title", ns).text, data["title"])
                items = {item.attrib["id"]: item.attrib["href"] for item in opf.findall("opf:manifest/opf:item", ns)}
                for item in opf.findall("opf:spine/opf:itemref", ns):
                    self.assertIn("OEBPS/" + items[item.attrib["idref"]], zf.namelist())
                nav = ET.fromstring(zf.read("OEBPS/nav.xhtml"))
                for link in nav.findall(".//{http://www.w3.org/1999/xhtml}a"):
                    self.assertIn("OEBPS/" + link.attrib["href"], zf.namelist())
            self.assertEqual(source.read_bytes(), before)
            self.assertFalse(report["canon_write"])

    def test_empty_manuscript_export_creates_no_output(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "chapters").mkdir()
            (root / "scenes").mkdir()
            adapter = SimpleNamespace(project_root=root, project_id="empty")
            for output in (None, root / "custom" / "exports"):
                with self.subTest(output=output):
                    with self.assertRaisesRegex(ValueError, "no chapter or scene documents"):
                        export_manuscript(adapter, output_dir=output)
            self.assertFalse((root / "workbench").exists())
            self.assertFalse((root / "custom").exists())

    def test_empty_manuscript_export_preserves_existing_artifacts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / "exports"
            out.mkdir()
            originals = {"empty.md": b"previous markdown", "empty.epub": b"previous epub",
                         "export-report.json": b"previous report"}
            for name, content in originals.items():
                (out / name).write_bytes(content)
            adapter = SimpleNamespace(project_root=root, project_id="empty")
            with self.assertRaisesRegex(ValueError, "no chapter or scene documents"):
                export_manuscript(adapter, output_dir=out)
            self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, originals)

    def test_initialized_scaffold_is_not_a_manuscript(self):
        # Real initializer, synthetic project only.
        # Source checkouts, bundles and installations all keep runtime skills as siblings.
        skills_root = Path(__file__).resolve().parents[3]
        init = skills_root / "long-form-novel-writer/scripts/init_novel_project.py"
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(
                [sys.executable, str(init), "--title", "Synthetic Empty Scaffold",
                 "--slug", "empty-scaffold", "--root", td],
                check=True, capture_output=True, encoding="utf-8",
            )
            root = Path(td) / "empty-scaffold"
            source = root / "scenes" / "README.md"
            self.assertTrue(source.is_file())
            before = source.read_bytes()
            result = subprocess.run(
                [sys.executable, "-m", "novel_judge.cli", "export-manuscript", str(root)],
                cwd=Path(__file__).resolve().parents[1],
                capture_output=True, encoding="utf-8",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("no chapter or scene documents", result.stderr)
            self.assertFalse((root / "workbench" / "exports").exists())
            self.assertEqual(source.read_bytes(), before)

    def test_manuscript_export_admits_first_nonempty_tier(self):
        scenarios = (
            ("legacy", "scenes/001.md", []),
            ("interactive", "interactive/scenes/001.MD", ["scenes/001.md"]),
            ("chapter", "chapters/001.md", ["interactive/scenes/001.md", "scenes/001.md"]),
        )
        namespaces = {"opf": "http://www.idpf.org/2007/opf", "x": "http://www.w3.org/1999/xhtml"}
        for label, winner, lower in scenarios:
            with self.subTest(tier=label), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                fixtures = {
                    "chapters/README.md": "# 合成說明一\n",
                    "interactive/scenes/ReadMe.MD": "# 合成說明二\n",
                    "scenes/README.md": "# 合成說明三\n",
                    winner: "# 合成正稿\n門往裡開。\n",
                    **{path: "# 不在本次匯出\n" for path in lower},
                }
                for name, text in fixtures.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(text.encode("utf-8"))
                (root / "chapters" / "notes.md").mkdir()
                report = export_manuscript(SimpleNamespace(project_root=root, project_id="synthetic"))
                self.assertEqual(report["document_count"], 1)
                self.assertFalse(report["canon_write"])
                md = Path(report["markdown_path"]).read_text(encoding="utf-8")
                self.assertEqual(md.count("合成正稿"), 1)
                self.assertIn("門往裡開。", md)
                self.assertNotIn("合成說明", md)
                self.assertNotIn("不在本次匯出", md)
                with zipfile.ZipFile(report["epub_path"]) as epub:
                    opf = ET.fromstring(epub.read("OEBPS/content.opf"))
                    items = {item.attrib["id"]: item.attrib["href"]
                             for item in opf.findall("opf:manifest/opf:item", namespaces)}
                    spine = opf.findall("opf:spine/opf:itemref", namespaces)
                    self.assertEqual(len(spine), 1)
                    page = ET.fromstring(epub.read("OEBPS/" + items[spine[0].attrib["idref"]]))
                    self.assertEqual(page.find("x:body/x:h1", namespaces).text, "合成正稿")
                    self.assertIn("門往裡開。", "".join(page.itertext()))
                self.assertEqual({name: (root / name).read_bytes() for name in fixtures},
                                 {name: text.encode("utf-8") for name, text in fixtures.items()})

    def test_one_chapter_export_still_preserves_source(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "chapters").mkdir()
            chapter = root / "chapters" / "001.md"
            original = "# 合成章節\n門開了。\n".encode("utf-8")
            chapter.write_bytes(original)
            adapter = SimpleNamespace(project_root=root, project_id="one")
            report = export_manuscript(adapter)
            self.assertEqual(report["document_count"], 1)
            self.assertTrue(Path(report["epub_path"]).is_file())
            self.assertEqual(chapter.read_bytes(), original)

    def test_workbench_refresh_writes_projection_only(self):
        with tempfile.TemporaryDirectory() as td:
            a = self.adapter(td, frozen=True)
            before = a.store.load_state()["state_hash"]
            original = (Path(td) / "interactive" / "scenes" / "T0001.md").read_text()
            status = studio_status(a)
            self.assertTrue(status["frozen"])
            self.assertFalse(status["accept_enabled"])
            self.assertFalse(status["canon_write"])
            out = write_workbench_projection(a)
            self.assertFalse(out["canon_write"])
            self.assertTrue(out["frozen"])
            html = (Path(td) / "workbench" / "index.html").read_text(encoding="utf-8")
            self.assertIn("恢復卡", html)
            self.assertIn("Scene Studio", html)
            self.assertIn("凍結：只可預覽", html)
            self.assertEqual(a.store.load_state()["state_hash"], before)
            self.assertEqual((Path(td) / "interactive" / "scenes" / "T0001.md").read_text(), original)
if __name__ == "__main__":
    unittest.main()
