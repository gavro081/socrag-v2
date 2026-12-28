"""Process one document without starting a Knowledge Base sync."""
import base64
import io
import json
import logging
import os
from pathlib import Path
import re
from urllib.parse import quote
import uuid
import xml.etree.ElementTree as ET
import zipfile

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

if __package__:
    from .markdown_metadata import HEADER, attributes_for
else:  # Lambda deployment package
    from markdown_metadata import HEADER, attributes_for

MAX_BYTES = 1024 * 1024
MAX_BINARY_BYTES = 5 * 1024 * 1024
MAX_PPTX_XML_BYTES = 20 * 1024 * 1024
SAMPLE_SECTIONS = 3
SAMPLE_MAX_CHARS = 6000
VALID_STATUSES = {"current", "presumed_current", "historical", "currentness_unresolved"}
VALID_DOC_TYPES = {"administrative", "educational"}
CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}
STORAGE_ERRORS = (BotoCoreError, ClientError, OSError)
log = logging.getLogger(__name__)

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


def _extract_pdf_bytes(raw: bytes) -> tuple[str, str]:
    from pypdf import PdfReader  # noqa: PLC0415

    reader = PdfReader(io.BytesIO(raw))
    pages = []
    for idx, page in enumerate(reader.pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"## Page {idx}\n\n{text}")
    body = "\n\n".join(pages).strip()
    sample = "\n\n".join(pages[:SAMPLE_SECTIONS])[:SAMPLE_MAX_CHARS]
    return body, sample


def _extract_pptx_bytes(raw: bytes) -> tuple[str, str]:
    slides = []
    total_read = 0
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        slide_names = []
        for name in archive.namelist():
            match = re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)
            if match:
                slide_names.append((int(match.group(1)), name))
        slide_names.sort()
        for idx, name in slide_names:
            info = archive.getinfo(name)
            total_read += info.file_size
            if total_read > MAX_PPTX_XML_BYTES:
                raise ValueError("Presentation XML is too large.")
            root = ET.fromstring(archive.read(name))
            paragraphs = []
            for para in root.iter():
                if para.tag.endswith("}p") or para.tag == "p":
                    runs = [
                        node.text for node in para.iter()
                        if (node.tag.endswith("}t") or node.tag == "t") and node.text
                    ]
                    line = "".join(runs).strip()
                    if line:
                        paragraphs.append(line)
            if paragraphs:
                slides.append(f"## Slide {idx}\n\n" + "\n\n".join(paragraphs))
    body = "\n\n".join(slides).strip()
    sample = "\n\n".join(slides[:SAMPLE_SECTIONS])[:SAMPLE_MAX_CHARS]
    return body, sample


def _draft_metadata(filename: str, sample: str) -> dict:
    model_id = os.environ.get("MODEL_ID")
    if not model_id or not sample.strip():
        return {}
    region = os.environ.get("REGION") or os.environ.get("AWS_REGION") or "eu-north-1"
    try:
        client = boto3.client(
            "bedrock-runtime", region_name=region,
            config=Config(connect_timeout=3, read_timeout=12, retries={"total_max_attempts": 1}),
        )
        res = client.converse(
            modelId=model_id,
            system=[{"text": DRAFT_PROMPT}],
            messages=[{
                "role": "user",
                "content": [{"text": f"Filename: {filename}\n\nExcerpt (first pages/slides):\n{sample}"}],
            }],
            inferenceConfig={"maxTokens": 300, "temperature": 0.0},
        )
        raw = "".join(b["text"] for b in res["output"]["message"]["content"] if "text" in b).strip()
        if raw.startswith("```"):
            raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL).strip()
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        log.warning("Could not draft metadata with Bedrock; falling back to defaults", exc_info=True)
        return {}


class DocumentError(Exception):
    def __init__(self, code, message, *, restored=False):
        super().__init__(message)
        self.code = code
        self.restored = restored


def snapshot(s3, bucket, key):
    # A missing GetObject may return 403 with prefix-scoped ListBucket access.
    entries = s3.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1).get("Contents", [])
    if not entries or entries[0]["Key"] != key:
        return None
    obj = s3.get_object(Bucket=bucket, Key=key)
    return {"ContentType": obj["ContentType"], "Body": obj["Body"].read()}


def _save_document(s3, bucket, filename, body, metadata, original):
    key = "documents/staff-" + filename
    lock = "upload-locks/staff-" + filename
    owner = uuid.uuid4().hex
    try:
        etag = s3.put_object(Bucket=bucket, Key=lock, Body=owner.encode(), IfNoneMatch="*")["ETag"]
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] in (409, 412):
            raise DocumentError(409, "This filename is locked. Try again later. If it stays locked, "
                                     "ask the team to check the upload before syncing.") from exc
        raise

    objects = {key: (body, "text/markdown; charset=utf-8"), key + ".metadata.json": (metadata, "application/json")}
    if original:
        name, raw = original
        objects["originals/staff-" + name] = (raw, CONTENT_TYPES[Path(name).suffix.lower()])
    release = True
    try:
        previous = {name: snapshot(s3, bucket, name) for name in objects}
        # Keep the previous objects outside the KB prefix for recovery after a hard timeout.
        backup = json.dumps({"owner": owner, "previous": previous},
                            default=lambda data: base64.b64encode(data).decode("ascii"))
        etag = s3.put_object(Bucket=bucket, Key=lock, Body=backup.encode(), IfMatch=etag)["ETag"]
        attempted = []
        # An unexpected interruption during any write must leave the backup in place.
        release = False
        try:
            for name, (data, content_type) in objects.items():
                attempted.append(name)  # A lost response can hide a successful PUT.
                s3.put_object(Bucket=bucket, Key=name, Body=data, ContentType=content_type)
            release = True
        except STORAGE_ERRORS:
            log.exception("Staff upload failed, restoring previous objects")
            restored = True
            for name in reversed(attempted):
                try:
                    if previous[name] is None:
                        s3.delete_object(Bucket=bucket, Key=name)
                    else:
                        s3.put_object(Bucket=bucket, Key=name, **previous[name])
                except STORAGE_ERRORS:
                    log.exception("Recovery failed for %s", name)
                    restored = False
            if not restored:
                raise DocumentError(500, "Upload recovery failed. Ask the team to restore the "
                                         "document and related files before syncing.")
            release = True
            raise DocumentError(503, "Upload failed. Previous state restored. Try again.", restored=True)
    finally:
        if release:
            s3.delete_object(Bucket=bucket, Key=lock, IfMatch=etag)


def _apply_draft(attributes: dict, drafted: dict, had_header_title: bool) -> None:
    title = " ".join(str(drafted.get("title") or "").split()).strip()
    if title and not had_header_title:
        attributes["title"] = title
    doc_date = " ".join(str(drafted.get("document_date") or "").split()).strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", doc_date) and "document_date" not in attributes:
        attributes["document_date"] = doc_date
    status = " ".join(str(drafted.get("current_status") or "").split()).strip()
    if status in VALID_STATUSES and "current_status" not in attributes:
        attributes["current_status"] = status
    note = " ".join(str(drafted.get("assistant_note") or "").split()).strip()
    if note and "assistant_note" not in attributes:
        attributes["assistant_note"] = note


def output_name(filename):
    if (not isinstance(filename, str)
            or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.(md|txt|pdf|pptx)", filename, re.I)
            or len(filename.encode()) > 255):
        raise DocumentError(400, "Check the document filename.")

    ext = Path(filename).suffix.lower()
    out_filename = filename if ext == ".md" else f"{Path(filename).stem}.md"
    if len(out_filename.encode()) > 255:
        raise DocumentError(400, "Check the document filename.")
    return out_filename


def process_document(filename: str, raw: bytes, *, doc_type=None, auto_metadata=False,
                     title=None, authority_url=None) -> dict:
    """Save one file and return its output name. Callers decide when to sync."""
    out_filename = output_name(filename)
    ext = Path(filename).suffix.lower()
    if doc_type is not None and (not isinstance(doc_type, str) or doc_type not in VALID_DOC_TYPES):
        raise DocumentError(400, "Invalid document type.")
    if len(raw) > (MAX_BYTES if ext == ".md" else MAX_BINARY_BYTES):
        raise DocumentError(413, "Choose Markdown up to 1 MiB or TXT, PDF or PPTX up to 5 MiB.")

    header = ""
    original = None
    if ext in {".md", ".txt"}:
        try:
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise DocumentError(400, "Choose a UTF-8 text file.") from exc
        match = HEADER.match(content) if ext == ".md" else None
        body = content[match.end():] if match else content
        header = match.group(1) if match else ""
        sample = body[:SAMPLE_MAX_CHARS]
    else:
        original = (filename, raw)
        try:
            body, sample = _extract_pdf_bytes(raw) if ext == ".pdf" else _extract_pptx_bytes(raw)
        except Exception as exc:
            log.warning("Could not extract text from %s: %s", filename, exc)
            raise DocumentError(400, "Could not extract text from this PDF or PPTX.") from exc

    if not body.strip():
        raise DocumentError(400, "The document body is empty.")

    attributes = attributes_for(out_filename, header)
    had_header_title = bool(re.search(r"(?:^|\|\s*)title\s*:", header))
    if auto_metadata and not header:
        _apply_draft(attributes, _draft_metadata(filename, sample), had_header_title)
    if title:
        attributes["title"] = title
    if authority_url:
        attributes["source_url"] = authority_url
    elif ext in {".pdf", ".pptx"} and "source_url" not in attributes:
        attributes["source_url"] = f"/api/docs/download?file={quote(f'staff-{filename}', safe='')}"
    if doc_type:
        attributes["doc_type"] = doc_type

    metadata = json.dumps({"metadataAttributes": attributes}, ensure_ascii=False, sort_keys=True).encode()
    if len(metadata) > 10 * 1024:
        raise DocumentError(400, "Document metadata exceeds 10 KiB.")

    try:
        s3 = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3,
                                              retries={"total_max_attempts": 2}))
        _save_document(s3, os.environ["DOCUMENTS_BUCKET"], out_filename, body.encode(), metadata, original)
    except STORAGE_ERRORS as exc:
        log.exception("Could not confirm staff upload")
        raise DocumentError(503, "Could not confirm upload. Try again before syncing.") from exc
    return {"filename": out_filename}
