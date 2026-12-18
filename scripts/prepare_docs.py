#!/usr/bin/env python3
"""Convert local PDF, PPTX, TXT or MD files into Markdown with a drafted metadata header.

Text only: images and diagrams in slides/PDFs are intentionally skipped (out of scope).
Review the drafted <!-- ... --> header before running scripts/kb_upload.py.

Optional packages for PDF and PPTX extraction:
    pip install pypdf python-pptx

Examples:
    python scripts/prepare_docs.py lecture1.pptx --url https://courses.finki.ukim.mk/...
    python scripts/prepare_docs.py rulebook.pdf --no-llm --out rag/documents/
    python scripts/prepare_docs.py notes.pdf --model eu.anthropic.claude-haiku-4-5-20251001-v1:0
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rag" / "docs_lambda"))
from markdown_metadata import HEADER, attributes_for  # noqa: E402

REGION = "eu-north-1"
DEFAULT_MODEL = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
DEFAULT_OUT = ROOT / "rag" / "documents"
SAMPLE_SECTIONS = 3
SAMPLE_MAX_CHARS = 6000
VALID_STATUSES = {"current", "presumed_current", "historical", "currentness_unresolved"}
VALID_DOC_TYPES = {"administrative", "educational"}

DRAFT_PROMPT = """\
You extract metadata from the beginning of a university document or lecture presentation
(mostly Macedonian Cyrillic or English). Return ONLY a valid JSON object with these keys:
- "title": concise human-readable title in the document's language (no filename extension)
- "document_date": ISO date "YYYY-MM-DD" if explicitly stated, otherwise "unresolved"
- "current_status": one of "current", "presumed_current", "historical", or "currentness_unresolved"
  (use "currentness_unresolved" unless the excerpt itself explicitly states it is superseded/historical)
- "assistant_note": "" unless there is a genuine warning that rules may be outdated/superseded (never a generic summary)

Do not invent URLs, dates, or facts not present in the excerpt. Return JSON only, no markdown fences.
"""


_MK_CYRILLIC = str.maketrans({
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ѓ": "gj", "е": "e",
    "ж": "zh", "з": "z", "ѕ": "dz", "и": "i", "ј": "j", "к": "k", "л": "l",
    "љ": "lj", "м": "m", "н": "n", "њ": "nj", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "ќ": "kj", "у": "u", "ф": "f", "х": "h", "ц": "c",
    "ч": "ch", "џ": "dzh", "ш": "sh",
})


def _slugify(stem: str) -> str:
    translit = stem.strip().lower().translate(_MK_CYRILLIC)
    slug = re.sub(r"[^a-z0-9]+", "-", translit).strip("-")
    slug = slug or "document"
    if slug.startswith("staff-"):
        raise ValueError(f"Output name '{slug}.md' uses the reserved 'staff-' prefix. Rename with --name.")
    return slug


def _sanitize_value(value: str) -> str:
    # Keep values compatible with the ` | ` field separator and HTML comment boundary.
    text = " ".join(str(value or "").split())
    text = text.replace(" | ", " / ").replace("-->", "->")
    return text.strip()


def _extract_pdf(path: Path) -> tuple[str, list[str], list[str]]:
    try:
        from pypdf import PdfReader  # noqa: PLC0415
    except ModuleNotFoundError as exc:
        sys.exit(f"Missing package ({exc.name}). Run: pip install pypdf")
    reader = PdfReader(str(path))
    pages: list[str] = []
    warnings: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if len(text) < 20:
            warnings.append(f"page {idx}: very little/no extractable text (possibly scanned or image-only)")
        if text:
            pages.append(f"## Page {idx}\n\n{text}")
    body = "\n\n".join(pages).strip()
    return body, pages[:SAMPLE_SECTIONS], warnings


def _extract_pptx(path: Path) -> tuple[str, list[str], list[str]]:
    try:
        from pptx import Presentation  # noqa: PLC0415
    except ModuleNotFoundError as exc:
        sys.exit(f"Missing package ({exc.name}). Run: pip install python-pptx")
    prs = Presentation(str(path))
    slides: list[str] = []
    warnings: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        parts: list[str] = []
        title_shape = getattr(slide.shapes, "title", None)
        title_text = title_shape.text.strip() if title_shape and title_shape.has_text_frame else ""
        for shape in slide.shapes:
            if shape == title_shape:
                continue
            if getattr(shape, "has_text_frame", False):
                txt = shape.text_frame.text.strip()
                if txt:
                    parts.append(txt)
            elif getattr(shape, "has_table", False):
                rows = []
                for row in shape.table.rows:
                    cells = [" ".join(cell.text.split()) for cell in row.cells]
                    rows.append(" | ".join(cells))
                if rows:
                    parts.append("\n".join(rows))
        heading = f"## Slide {idx}" + (f": {title_text}" if title_text else "")
        content = "\n\n".join(parts).strip()
        if not title_text and not content:
            warnings.append(f"slide {idx}: no extractable text (images/diagrams are skipped)")
            continue
        slides.append(f"{heading}\n\n{content}".strip() if content else heading)
    body = "\n\n".join(slides).strip()
    return body, slides[:SAMPLE_SECTIONS], warnings


def _extract_text(path: Path) -> tuple[str, list[str], list[str]]:
    text = path.read_text(encoding="utf-8")
    existing = HEADER.match(text)
    body = text[existing.end():].strip() if existing else text.strip()
    chunks = [c.strip() for c in re.split(r"\n{2,}", body) if c.strip()]
    return body, chunks[:12], []


def extract_document(path: Path) -> tuple[str, str, list[str]]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        body, sample_parts, warnings = _extract_pdf(path)
    elif suffix == ".pptx":
        body, sample_parts, warnings = _extract_pptx(path)
    elif suffix in {".txt", ".md"}:
        body, sample_parts, warnings = _extract_text(path)
    else:
        raise ValueError(f"Unsupported file type '{suffix}'. Use .pdf, .pptx, .txt or .md.")
    sample = "\n\n".join(sample_parts)[:SAMPLE_MAX_CHARS]
    return body, sample, warnings


def _parse_model_json(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Model did not return a JSON object.")
    return data


def draft_metadata_with_bedrock(filename: str, sample: str, model_id: str, region: str) -> dict:
    import boto3  # noqa: PLC0415

    client = boto3.client("bedrock-runtime", region_name=region)
    response = client.converse(
        modelId=model_id,
        system=[{"text": DRAFT_PROMPT}],
        messages=[{
            "role": "user",
            "content": [{"text": f"Filename: {filename}\n\nExcerpt (first pages/slides):\n{sample}"}],
        }],
        inferenceConfig={"maxTokens": 300, "temperature": 0.0},
    )
    text = "".join(
        block["text"] for block in response["output"]["message"]["content"] if "text" in block
    )
    return _parse_model_json(text)


def build_header(
    filename: str,
    drafted: dict,
    *,
    source_url: str | None = None,
    last_verified: str | None = None,
    doc_type: str | None = None,
) -> str:
    title = _sanitize_value(drafted.get("title") or Path(filename).stem)
    url = _sanitize_value(source_url or "unresolved")
    doc_date = _sanitize_value(drafted.get("document_date") or "unresolved")
    if doc_date != "unresolved" and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc_date):
        doc_date = "unresolved"
    status = _sanitize_value(drafted.get("current_status") or "currentness_unresolved")
    if status not in VALID_STATUSES:
        status = "currentness_unresolved"
    note = _sanitize_value(drafted.get("assistant_note") or "")

    parts = [
        f"title: {title}",
        f"authority_url: {url}",
        f"document_date: {doc_date}",
        f"current_status: {status}",
    ]
    if last_verified:
        parts.append(f"last_verified: {_sanitize_value(last_verified)}")
    if doc_type in VALID_DOC_TYPES:
        parts.append(f"doc_type: {doc_type}")
    if note:
        parts.append(f"assistant_note: {note}")
    return f"<!-- {' | '.join(parts)} -->"


def prepare_file(
    path: Path,
    *,
    out_dir: Path,
    out_name: str | None = None,
    source_url: str | None = None,
    last_verified: str | None = None,
    doc_type: str | None = None,
    use_llm: bool = True,
    model_id: str = DEFAULT_MODEL,
    region: str = REGION,
    overwrite: bool = False,
) -> Path:
    if not path.exists():
        raise FileNotFoundError(path)
    target_stem = _slugify(Path(out_name).stem if out_name else path.stem)
    target = out_dir / f"{target_stem}.md"
    if target.exists() and not overwrite:
        raise FileExistsError(f"{target} already exists. Pass --overwrite to replace it.")

    body, sample, warnings = extract_document(path)
    if not body:
        raise ValueError(f"No extractable text found in {path}.")

    if use_llm:
        drafted = draft_metadata_with_bedrock(path.name, sample, model_id=model_id, region=region)
    else:
        drafted = {"title": path.stem, "document_date": "unresolved", "current_status": "currentness_unresolved"}

    resolved_doc_type = doc_type or ("educational" if path.suffix.lower() == ".pptx" else "administrative")
    header = build_header(
        target.name, drafted, source_url=source_url, last_verified=last_verified, doc_type=resolved_doc_type
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    target.write_text(f"{header}\n\n{body}\n", encoding="utf-8")

    # Sanity-check round-trip against the shared parser.
    match = HEADER.match(target.read_text(encoding="utf-8"))
    parsed = attributes_for(target.name, match.group(1) if match else "")
    print(f"Wrote {target} ({len(body)} chars)")
    print(json.dumps(parsed, ensure_ascii=False, indent=2))
    for warning in warnings:
        print(f"  WARN: {warning}", file=sys.stderr)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("files", nargs="+", type=Path, help="local .pdf, .pptx, .txt or .md files")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output folder (default: {DEFAULT_OUT})")
    parser.add_argument("--name", help="custom output filename (single input file only)")
    parser.add_argument("--url", help="official authority_url for the document (never guessed by the model)")
    parser.add_argument("--verified", help="optional last_verified ISO date (e.g. 2026-12-18)")
    parser.add_argument("--doc-type", choices=sorted(VALID_DOC_TYPES),
                        help="document category: administrative (default for pdf/md/txt) or educational (default for pptx)")
    parser.add_argument("--no-llm", action="store_true", help="skip Bedrock metadata drafting and write a template header")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Bedrock model for metadata drafting (default: {DEFAULT_MODEL})")
    parser.add_argument("--region", default=REGION, help=f"AWS region for Bedrock (default: {REGION})")
    parser.add_argument("--overwrite", action="store_true", help="overwrite existing output Markdown files")
    args = parser.parse_args()

    if args.name and len(args.files) != 1:
        parser.error("--name can only be used with a single input file.")

    for file_path in args.files:
        prepare_file(
            file_path,
            out_dir=args.out,
            out_name=args.name,
            source_url=args.url,
            last_verified=args.verified,
            doc_type=args.doc_type,
            use_llm=not args.no_llm,
            model_id=args.model,
            region=args.region,
            overwrite=args.overwrite,
        )

    print("\nNext: review the drafted <!-- ... --> header(s), then run:")
    print("  python scripts/kb_upload.py --dry-run")
    print("  python scripts/kb_upload.py   # uploads & syncs dev KB (tell the team first)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
