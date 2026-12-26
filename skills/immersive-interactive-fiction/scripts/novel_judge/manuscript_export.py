from __future__ import annotations

"""Export a read-only manuscript copy. Never rewrites canonical prose."""

import html
import json
import re
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .canonical import sha256_json

EXPORT_SCHEMA = "minis.manuscript-export.v1"
# A title must be nonempty and on the same physical line as its marker.
_MD_HEADING = re.compile(r"^#[^\S\r\n]+(\S[^\r\n]*)$", re.M)
_XML_FORBIDDEN = re.compile(r"[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _validate_xml_text(title: str, docs: list[dict[str, Any]]) -> None:
    """Reject XML 1.0-invalid input before creating or replacing any export."""
    if _XML_FORBIDDEN.search(title):
        raise ValueError("Publication title contains a character forbidden by XML 1.0")
    for doc in docs:
        if _XML_FORBIDDEN.search(doc["title"]) or _XML_FORBIDDEN.search(doc["text"]):
            raise ValueError("Manuscript document contains a character forbidden by XML 1.0")


def _collect_documents(project_root: Path) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    tiers = (
        (project_root / "chapters", "chapter"),
        (project_root / "interactive" / "scenes", "scene"),
        (project_root / "scenes", "scene"),
    )
    for directory, kind in tiers:
        if not directory.is_dir():
            continue
        paths = sorted(
            path for path in directory.iterdir()
            if path.name.casefold().endswith(".md")
            and path.name.casefold() != "readme.md"
            and path.is_file()
        )
        if paths:
            break
    else:
        return docs
    for index, path in enumerate(paths, start=1):
        text = path.read_text(encoding="utf-8")
        title_match = _MD_HEADING.search(text)
        title = (title_match.group(1).strip() if title_match else path.stem)
        docs.append({
            "index": index,
            "id": path.stem,
            "kind": kind,
            "title": title,
            "path": str(path.relative_to(project_root)),
            "text": text,
            "chars": len(text),
        })
    return docs


def _body_without_leading_title(doc: dict[str, Any]) -> str:
    """Remove only the first-line heading already emitted as this document's title."""
    text = doc["text"]
    first_line, _, body = text.partition("\n")
    heading = _MD_HEADING.fullmatch(first_line) if first_line.startswith(("# ", "#\t")) else None
    title = heading.group(1).strip() if heading else ""
    return body if title and title == doc["title"] else text


def _markdown_book(title: str, docs: list[dict[str, Any]], *, frozen: bool) -> str:
    lines = [f"# {title}", "", f"_匯出複本，非正式正典。frozen={frozen}_", ""]
    for doc in docs:
        lines.append(f"## {doc['index']:04d} · {doc['title']}")
        lines.append("")
        body = doc["text"]
        if body.startswith("# "):
            body = body.split("\n", 1)[1] if "\n" in body else ""
        lines.append(body.rstrip())
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _xhtml(title: str, body: str) -> str:
    escaped = html.escape(body).replace("\n", "<br/>\n")
    return (
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>"
        "<html xmlns=\"http://www.w3.org/1999/xhtml\" xml:lang=\"zh-Hant\">"
        f"<head><title>{html.escape(title)}</title></head>"
        f"<body><h1>{html.escape(title)}</h1><p>{escaped}</p></body></html>"
    )


def _write_epub(path: Path, title: str, docs: list[dict[str, Any]], *, modified: str) -> None:
    container = (
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>"
        "<container version=\"1.0\" xmlns=\"urn:oasis:names:tc:opendocument:xmlns:container\">"
        "<rootfiles><rootfile full-path=\"OEBPS/content.opf\" "
        "media-type=\"application/oebps-package+xml\"/></rootfiles></container>"
    )
    manifest_items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>']
    spine = []
    nav_lis = []
    for doc in docs:
        item_id = f"doc{doc['index']:04d}"
        href = f"text/{item_id}.xhtml"
        manifest_items.append(f'<item id="{item_id}" href="{href}" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{item_id}"/>')
        nav_lis.append(f'<li><a href="{href}">{html.escape(doc["title"])}</a></li>')
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" unique-identifier="bookid" version="3.0">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:identifier id="bookid">{html.escape(title)}</dc:identifier>
<dc:title>{html.escape(title)}</dc:title>
<dc:language>zh-Hant</dc:language>
<meta property="dcterms:modified">{html.escape(modified)}</meta>
</metadata>
<manifest>{''.join(manifest_items)}</manifest>
<spine>{''.join(spine)}</spine>
</package>
'''
    nav = (
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>"
        "<html xmlns=\"http://www.w3.org/1999/xhtml\" xmlns:epub=\"http://www.idpf.org/2007/ops\">"
        f"<head><title>{html.escape(title)}</title></head><body><nav epub:type=\"toc\"><ol>"
        f"{''.join(nav_lis)}</ol></nav></body></html>"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        zf.writestr("OEBPS/nav.xhtml", nav)
        for doc in docs:
            item_id = f"doc{doc['index']:04d}"
            zf.writestr(
                f"OEBPS/text/{item_id}.xhtml",
                _xhtml(doc["title"], _body_without_leading_title(doc)),
            )


def export_manuscript(adapter: Any, *, output_dir: str | Path | None = None) -> dict[str, Any]:
    root = Path(adapter.project_root)
    freeze = (root / "PROJECT-FROZEN.json").is_file()
    meta = {}
    pointer = root / "project.json"
    if pointer.is_file():
        try:
            meta = json.loads(pointer.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {}
    title = str(meta.get("title") or adapter.project_id)
    docs = _collect_documents(root)
    if not docs:
        raise ValueError("Cannot export manuscript: no chapter or scene documents found.")
    _validate_xml_text(title, docs)
    out = Path(output_dir) if output_dir else (root / "workbench" / "exports")
    out.mkdir(parents=True, exist_ok=True)
    md_path = out / f"{adapter.project_id}.md"
    epub_path = out / f"{adapter.project_id}.epub"
    # EPUB 3 requires UTC, second precision, and a trailing Z.
    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    report = {
        "schema": EXPORT_SCHEMA,
        "generated_at": generated_at,
        "project_id": adapter.project_id,
        "title": title,
        "frozen": freeze,
        "document_count": len(docs),
        "chars": sum(d["chars"] for d in docs),
        "markdown_path": str(md_path),
        "epub_path": str(epub_path),
        "canon_write": False,
        "note": "複本匯出；不修改 chapters／scenes／事件正典",
    }
    report["report_hash"] = sha256_json({k: v for k, v in report.items() if k != "report_hash"})
    report_path = out / "export-report.json"
    # Finish generating every artifact before replacing a previous export.
    # The same-filesystem replaces are per file, not a multi-file transaction.
    with TemporaryDirectory(prefix=".manuscript-export-", dir=out) as tmp:
        stage = Path(tmp)
        (stage / md_path.name).write_text(_markdown_book(title, docs, frozen=freeze), encoding="utf-8")
        _write_epub(stage / epub_path.name, title, docs, modified=generated_at)
        (stage / report_path.name).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for target in (md_path, epub_path, report_path):
            (stage / target.name).replace(target)
    return report
