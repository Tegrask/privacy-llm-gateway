# 0005: Real document formats, classification from labels, quarantine when unlabeled

## Context
Company knowledge is mostly PDF and Word, not Markdown. The RAG must read these formats and,
more importantly, know each file's classification and audience. That information lives in
different places: Word files carry a Microsoft Purview sensitivity label in their custom
properties (`MSIP_Label_<guid>_Name`); PDFs usually do not, their access is defined by the
library/folder they sit in.

## Decision
- One reader per format (`rag/documents.py`): Markdown (front matter), DOCX (python-docx,
  headings from styles, Purview label), PDF (pypdf, per page, repeated headers/footers removed,
  heading detection), TXT.
- Metadata is merged from the file itself and a `manifest.yaml` (stand-in for a permissions
  export of the document library). **If they disagree, the stricter classification wins.**
- A file with no classification or no groups is **quarantined** and reported by the ingest,
  never indexed with a default. A wrong default would either leak or hide documents silently.
- PDF chunks keep the page number, so citations and "open original" point to the page.
- The source viewer and the original-file endpoint read through the same RLS policy as search.
  "Not allowed" and "does not exist" return the same 404.

pypdf was chosen over PyMuPDF because PyMuPDF is AGPL-licensed.

## Consequences
- Scanned PDFs (images only) yield no text; they would need OCR before ingestion.
- The Purview label is read, not verified: whoever can write the file can change the label.
  The manifest (from the permission system) is therefore a second, independent source.
