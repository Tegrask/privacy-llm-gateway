"""Load documents in the formats companies actually use, with their classification.

Formats and where the classification comes from:

  .md    front matter                       (docs-as-code, wikis in Git)
  .docx  embedded Microsoft Purview label   (custom property MSIP_Label_<guid>_Name)
  .pdf   permissions export of the library  (data/documents/manifest.yaml, like SharePoint)
  .txt   manifest only

Rules (fail closed):
  * if sources disagree, the STRICTEST classification wins
  * a file without classification or without groups is quarantined: not indexed, reported
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree

import yaml
from pydantic import BaseModel

from ..policy import Classification

SUPPORTED = {".md", ".docx", ".pdf", ".txt"}
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n(.*)\Z", re.DOTALL)

# Purview label names (as many tenants configure them) -> our classification
PURVIEW_LABELS = {
    "public": Classification.PUBLIC,
    "general": Classification.INTERNAL,
    "internal": Classification.INTERNAL,
    "confidential": Classification.CONFIDENTIAL,
    "highly confidential": Classification.RESTRICTED,
    "restricted": Classification.RESTRICTED,
}


class DocumentMeta(BaseModel):
    id: str
    title: str
    lang: str
    classification: Classification
    groups: list[str]
    source_file: str = ""
    format: str = "md"
    label_source: str = ""  # where the classification came from, shown in the UI
    canary: str | None = None  # unique fact used by the permission-leak tests


@dataclass(frozen=True)
class Section:
    heading: str
    text: str
    page: int | None = None


@dataclass
class Document:
    meta: DocumentMeta
    sections: list[Section]
    path: Path

    @property
    def text(self) -> str:
        return "\n\n".join(s.text for s in self.sections)


@dataclass(frozen=True)
class Chunk:
    chunk_id: str
    doc: DocumentMeta
    ord: int
    heading: str
    content: str
    page: int | None = None

    def passage(self) -> str:
        """Text that gets embedded: the title and heading give the chunk its context."""
        return f"{self.doc.title}\n{self.heading}\n{self.content}"


@dataclass
class LoadReport:
    documents: list[Document] = field(default_factory=list)
    quarantined: list[tuple[str, str]] = field(default_factory=list)  # (file, reason)


class User(BaseModel):
    user_id: str
    name: str
    title: str
    lang: str
    clearance: Classification
    groups: list[str]

    def can_read(self, doc: DocumentMeta) -> bool:
        """Reference implementation of the access rule, used ONLY by tests and evals as an
        independent oracle. Production access control is the Postgres RLS policy."""
        return (self.clearance.level >= doc.classification.level
                and bool(set(self.groups) & set(doc.groups)))


# --- format readers: return (embedded metadata, title, sections) --------------------------

def _read_md(path: Path) -> tuple[dict, str | None, list[Section]]:
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = _FRONT_MATTER.match(text)
    meta, body = (yaml.safe_load(m.group(1)), m.group(2)) if m else ({}, text)
    if meta.get("classification"):
        meta["label_source"] = "front matter"
    sections = []
    for block in re.split(r"^## ", body.strip(), flags=re.MULTILINE):
        block = block.strip()
        if block:
            heading, _, content = block.partition("\n")
            sections.append(Section(heading.strip().lstrip("# "), content.strip()))
    return meta, meta.get("title"), sections


def _purview_label(path: Path) -> str | None:
    with zipfile.ZipFile(path) as z:
        if "docProps/custom.xml" not in z.namelist():
            return None
        root = ElementTree.fromstring(z.read("docProps/custom.xml"))
    for prop in root:
        name = prop.get("name", "")
        if name.startswith("MSIP_Label_") and name.endswith("_Name"):
            return "".join(prop.itertext()).strip()
    return None


def _read_docx(path: Path) -> tuple[dict, str | None, list[Section]]:
    from docx import Document as DocxDocument

    doc = DocxDocument(str(path))
    meta: dict = {}
    label = _purview_label(path)
    if label and label.lower() in PURVIEW_LABELS:
        meta["classification"] = PURVIEW_LABELS[label.lower()].value
        meta["label_source"] = f"Purview label “{label}”"
    if doc.core_properties.language:
        meta["lang"] = doc.core_properties.language
    title = doc.core_properties.title or None
    sections, heading, buf = [], None, []
    for p in doc.paragraphs:
        style = (p.style.name or "").lower()
        text = p.text.strip()
        if not text:
            continue
        if style == "title":
            title = title or text
        elif style.startswith("heading"):
            if buf:
                sections.append(Section(heading or title or "", "\n\n".join(buf)))
            heading, buf = text, []
        else:
            buf.append(text)
    if buf:
        sections.append(Section(heading or title or "", "\n\n".join(buf)))
    return meta, title, sections


_PDF_NOISE = re.compile(r"^(Lumora Group\s*\|.*|Page \d+( of \d+)?)$")


def _looks_like_heading(line: str) -> bool:
    return (len(line) <= 60 and not line.endswith((".", ",", ":", ";")) and line[:1].isupper()
            and len(line.split()) <= 8)


def _read_pdf(path: Path) -> tuple[dict, str | None, list[Section]]:
    """Text per page; headers/footers removed; headings by layout heuristics (short line,
    no final punctuation). Each section is split at page breaks so citations carry a page."""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    title = (reader.metadata.title if reader.metadata else None) or None
    sections: list[Section] = []
    heading = title or path.stem
    for page_no, page in enumerate(reader.pages, start=1):
        lines = [ln.strip() for ln in (page.extract_text() or "").splitlines()]
        lines = [ln for ln in lines if ln and not _PDF_NOISE.match(ln) and ln != title]
        paras: list[str] = []
        for ln in lines:
            if _looks_like_heading(ln):
                if paras:
                    sections.append(Section(heading, "\n\n".join(paras), page_no))
                heading, paras = ln, []
            elif paras and not paras[-1].endswith((".", "!", "?", ":")):
                paras[-1] += " " + ln  # re-join lines wrapped by the PDF layout
            else:
                paras.append(ln)
        if paras:
            sections.append(Section(heading, "\n\n".join(paras), page_no))
    return {}, title, sections


def _read_txt(path: Path) -> tuple[dict, str | None, list[Section]]:
    text = path.read_text(encoding="utf-8").strip()
    first, _, rest = text.partition("\n")
    return {}, first.strip(), [Section(first.strip(), rest.strip() or first.strip())]


READERS = {".md": _read_md, ".docx": _read_docx, ".pdf": _read_pdf, ".txt": _read_txt}


def _strictest(*values: str | None) -> Classification | None:
    found = [Classification(v) for v in values if v]
    return max(found, key=lambda c: c.level) if found else None


def load_documents(directory: Path) -> LoadReport:
    manifest_path = directory / "manifest.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    report = LoadReport()
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() not in SUPPORTED or path.name == manifest_path.name:
            continue
        embedded, title, sections = READERS[path.suffix.lower()](path)
        listed = manifest.get(path.name, {})
        classification = _strictest(embedded.get("classification"), listed.get("classification"))
        groups = listed.get("groups") or embedded.get("groups")
        if classification is None or not groups:
            report.quarantined.append((path.name, "no classification label" if classification is None
                                       else "no access groups"))
            continue
        label_sources = [s for s in (embedded.get("label_source"),
                                     "library export" if listed.get("classification") else None) if s]
        meta = DocumentMeta(
            id=listed.get("id") or embedded.get("id") or path.stem,
            title=title or path.stem, lang=listed.get("lang") or embedded.get("lang") or "en",
            classification=classification, groups=groups, source_file=path.name,
            format=path.suffix.lower().lstrip("."), label_source=" + ".join(label_sources),
            canary=listed.get("test_canary") or embedded.get("canary"))
        doc = Document(meta=meta, sections=[s for s in sections if s.text], path=path)
        if meta.canary and meta.canary not in doc.text:
            raise ValueError(f"{path.name}: canary {meta.canary!r} not found in extracted text")
        report.documents.append(doc)
    return report


def chunk_document(doc: Document, max_chars: int = 1200) -> list[Chunk]:
    """One chunk per section (per page for PDFs). Long sections are split at paragraph
    boundaries; a fixed token window would cut rules and tables in half."""
    chunks: list[Chunk] = []
    for s in doc.sections:
        parts, buf = [], ""
        for para in s.text.split("\n\n"):
            if buf and len(buf) + len(para) > max_chars:
                parts.append(buf)
                buf = para
            else:
                buf = f"{buf}\n\n{para}" if buf else para
        parts.append(buf)
        for part in parts:
            chunks.append(Chunk(chunk_id=f"{doc.meta.id}#{len(chunks)}", doc=doc.meta,
                                ord=len(chunks), heading=s.heading, content=part.strip(), page=s.page))
    return chunks


def load_users(path: Path) -> dict[str, User]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))["users"]
    return {uid: User(user_id=uid, **u) for uid, u in data.items()}
