"""Turn the Markdown sources in data/sample_sources into realistic PDF and DOCX files.

Real companies keep most knowledge in PDF and Word files. This builds a small, fictional but
realistic set:
  * PDF  with a classification banner in the header and "Page x of y" footers (noise that the
         parser must strip), permissions come from data/documents/manifest.yaml
  * DOCX with an embedded sensitivity label as Microsoft Purview writes it
         (custom properties MSIP_Label_<guid>_Name ...)

Usage: uv run python scripts/build_sample_docs.py
"""

import re
import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import yaml
from docx import Document as DocxDocument
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

ROOT = Path(__file__).resolve().parent.parent
SOURCES = ROOT / "data" / "sample_sources"
OUT = ROOT / "data" / "documents"

# file -> output format. Purview label names used by many companies.
FORMATS = {
    "02-press-lyon": "pdf", "03-travel-policy": "pdf", "10-postmortem": "pdf", "13-forecast": "pdf",
    "07-sales-playbook": "docx", "11-salary-bands": "docx", "12-hr-case": "docx",
    "15-onboarding": "docx",
}
PURVIEW_LABEL = {"public": "Public", "internal": "General", "confidential": "Confidential",
                 "restricted": "Highly Confidential"}
TENANT_ID = "6f1c2e0a-0000-4000-8000-lumora000001"  # fictional


def read_source(path: Path) -> tuple[dict, list[tuple[str, str]]]:
    text = path.read_text(encoding="utf-8")
    _, fm, body = text.split("---\n", 2)
    sections = []
    for block in re.split(r"^## ", body.strip(), flags=re.MULTILINE):
        if block.strip():
            heading, _, content = block.strip().partition("\n")
            sections.append((heading.strip(), content.strip()))
    return yaml.safe_load(fm), sections


def build_pdf(meta: dict, sections, target: Path) -> None:
    styles = getSampleStyleSheet()
    banner = meta["classification"].upper()

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawString(2 * cm, A4[1] - 1.2 * cm, f"Lumora Group  |  {banner}")
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Page {doc.page}")
        canvas.restoreState()

    story = [Paragraph(escape(meta["title"]), styles["Title"]), Spacer(1, 12)]
    for i, (heading, content) in enumerate(sections):
        if i and i % 2 == 0:
            story.append(PageBreak())  # several pages, so page numbers in citations matter
        story.append(Paragraph(escape(heading), styles["Heading2"]))
        for para in content.split("\n\n"):
            story.append(Paragraph(escape(para.replace("\n", " ")), styles["BodyText"]))
            story.append(Spacer(1, 6))
    doc = SimpleDocTemplate(str(target), pagesize=A4, title=meta["title"], author="Lumora Group",
                            topMargin=2.2 * cm, bottomMargin=2 * cm)
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)


def add_purview_label(docx_path: Path, label: str) -> None:
    """Write custom properties the way Microsoft Purview stores a sensitivity label."""
    label_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"lumora-label-{label}"))
    props = {
        f"MSIP_Label_{label_id}_Enabled": "true",
        f"MSIP_Label_{label_id}_Name": label,
        f"MSIP_Label_{label_id}_SiteId": TENANT_ID,
        f"MSIP_Label_{label_id}_Method": "Privileged",
    }
    items = "".join(
        f'<property fmtid="{{D5CDD505-2E9C-101B-9397-08002B2CF9AE}}" pid="{i}" name="{escape(k)}">'
        f"<vt:lpwstr>{escape(v)}</vt:lpwstr></property>" for i, (k, v) in enumerate(props.items(), 2))
    custom = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" '
              'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
              f"{items}</Properties>")
    tmp = docx_path.with_suffix(".tmp")
    with zipfile.ZipFile(docx_path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(b"</Types>", b'<Override PartName="/docProps/custom.xml" '
                                    b'ContentType="application/vnd.openxmlformats-officedocument.'
                                    b'custom-properties+xml"/></Types>')
            elif item.filename == "_rels/.rels":
                data = data.replace(b"</Relationships>", b'<Relationship Id="rIdCustom" '
                                    b'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                                    b'relationships/custom-properties" Target="docProps/custom.xml"/>'
                                    b"</Relationships>")
            dst.writestr(item, data)
        dst.writestr("docProps/custom.xml", custom)
    tmp.replace(docx_path)


def build_docx(meta: dict, sections, target: Path) -> None:
    doc = DocxDocument()
    doc.core_properties.title = meta["title"]
    doc.core_properties.language = meta["lang"]
    doc.core_properties.author = "Lumora Group"
    doc.add_heading(meta["title"], level=0)
    for heading, content in sections:
        doc.add_heading(heading, level=1)
        for para in content.split("\n\n"):
            doc.add_paragraph(para.replace("\n", " "))
    doc.save(target)
    add_purview_label(target, PURVIEW_LABEL[meta["classification"]])


def main() -> None:
    manifest = {}
    for stem, fmt in FORMATS.items():
        meta, sections = read_source(SOURCES / f"{stem}.md")
        target = OUT / f"{stem}.{fmt}"
        (build_pdf if fmt == "pdf" else build_docx)(meta, sections, target)
        entry = {"id": meta["id"], "groups": meta["groups"], "lang": meta["lang"]}
        if fmt == "pdf":  # PDFs carry no machine-readable label: the library export decides
            entry["classification"] = meta["classification"]
        if meta.get("canary"):
            entry["test_canary"] = meta["canary"]
        manifest[target.name] = entry
        print(f"{target.name:28} {meta['classification']:13} {fmt}")
    # A mis-configured library: the export says "internal", the Purview label inside the file
    # says "Highly Confidential". The ingestion must take the stricter one.
    manifest["11-salary-bands.docx"]["classification"] = "internal"
    header = ("# Permissions export of the document library (as e.g. SharePoint provides it).\n"
              "# Files not listed here and without an embedded label are quarantined, not indexed.\n")
    (OUT / "manifest.yaml").write_text(header + yaml.safe_dump(manifest, allow_unicode=True,
                                                               sort_keys=False), encoding="utf-8")
    (OUT / "meeting-notes-unlabeled.txt").write_text(
        "Notes from the Lyon team sync\n\nThe new office coffee machine arrives in May. Hiring "
        "plan for Lumora Bill still open; Marc Fontaine will share numbers next week.\n",
        encoding="utf-8")


if __name__ == "__main__":
    main()
