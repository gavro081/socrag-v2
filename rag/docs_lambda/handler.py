"""Save a staff document (MD, TXT, PDF or PPTX), metadata, and start KB sync."""
import base64
import binascii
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


def _start_sync() -> dict:
    kb_id = os.environ.get("KNOWLEDGE_BASE_ID")
    ds_id = os.environ.get("DATA_SOURCE_ID")
    if not kb_id or not ds_id:
        return {}
    region = os.environ.get("REGION") or os.environ.get("AWS_REGION") or "eu-north-1"
    try:
        client = boto3.client(
            "bedrock-agent", region_name=region,
            config=Config(connect_timeout=2, read_timeout=5, retries={"total_max_attempts": 1}),
        )
        job = client.start_ingestion_job(knowledgeBaseId=kb_id, dataSourceId=ds_id)["ingestionJob"]
        return {"sync": "started", "ingestion_job_id": job["ingestionJobId"]}
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConflictException":
            return {"sync": "already_running"}
        log.warning("Could not start KB sync after upload", exc_info=True)
        return {"sync": "failed"}
    except Exception:
        log.warning("Could not start KB sync after upload", exc_info=True)
        return {"sync": "failed"}


def snapshot(s3, bucket, key):
    # A missing GetObject may return 403 with prefix-scoped ListBucket access.
    entries = s3.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1).get("Contents", [])
    if not entries or entries[0]["Key"] != key:
        return None
    obj = s3.get_object(Bucket=bucket, Key=key)
    return {"ContentType": obj["ContentType"], "Body": obj["Body"].read()}


def save_pair(s3, bucket, filename, body, metadata, extra_payload=None):
    key = "documents/staff-" + filename
    lock = "upload-locks/staff-" + filename
    owner = uuid.uuid4().hex
    try:
        etag = s3.put_object(Bucket=bucket, Key=lock, Body=owner.encode(), IfNoneMatch="*")["ETag"]
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] in (409, 412):
            return response(409, {"error": "This filename is locked. Try again later. If it stays locked, "
                                           "ask the team to check the upload before syncing."})
        raise

    pair = {key: (body, "text/markdown; charset=utf-8"), key + ".metadata.json": (metadata, "application/json")}
    release = True
    try:
        previous = {name: snapshot(s3, bucket, name) for name in pair}
        # Keep the previous pair outside the KB prefix for recovery after a hard timeout.
        backup = json.dumps({"owner": owner, "previous": previous},
                            default=lambda data: base64.b64encode(data).decode("ascii"))
        etag = s3.put_object(Bucket=bucket, Key=lock, Body=backup.encode(), IfMatch=etag)["ETag"]
        attempted = []
        # An unexpected interruption during either write must leave the backup in place.
        release = False
        try:
            for name, (data, content_type) in pair.items():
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
                return response(500, {"error": "Upload recovery failed. Ask the team to restore the "
                                               "document and metadata before syncing."})
            release = True
            return response(503, {"error": "Upload failed. Previous state restored. Try again."})
    finally:
        if release:
            s3.delete_object(Bucket=bucket, Key=lock, IfMatch=etag)
    payload = {"filename": filename}
    if extra_payload:
        payload.update(extra_payload)
    return response(200, payload)


def response(status, payload):
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps(payload, ensure_ascii=False)}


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


def _handle_download(event):
    params = event.get("queryStringParameters") or {}
    name = params.get("file") or ""
    if (not isinstance(name, str)
            or not re.fullmatch(r"staff-[^/\\:\x00-\x1f\x7f]+\.(md|txt|pdf|pptx)", name, re.I)
            or len(name.encode()) > 265):
        return response(400, {"error": "Invalid file name."})
    key = f"originals/{name}"
    bucket = os.environ["DOCUMENTS_BUCKET"]
    try:
        s3 = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3,
                                              retries={"total_max_attempts": 2}))
        try:
            s3.head_object(Bucket=bucket, Key=key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                return response(404, {"error": "Document not found."})
            raise
        url = s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=300,
        )
        return response(200, {"url": url})
    except STORAGE_ERRORS:
        log.exception("Could not generate download link for %s", name)
        return response(503, {"error": "Could not prepare download link."})


def _handle_sync_status(event):
    params = event.get("queryStringParameters") or {}
    job_id = params.get("job_id") or ""
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", job_id):
        return response(400, {"error": "Invalid job_id."})
    kb_id = os.environ.get("KNOWLEDGE_BASE_ID")
    ds_id = os.environ.get("DATA_SOURCE_ID")
    if not kb_id or not ds_id:
        return response(503, {"error": "Knowledge Base sync status is not configured."})
    region = os.environ.get("REGION") or os.environ.get("AWS_REGION") or "eu-north-1"
    try:
        client = boto3.client(
            "bedrock-agent", region_name=region,
            config=Config(connect_timeout=2, read_timeout=4, retries={"total_max_attempts": 1}),
        )
        job = client.get_ingestion_job(
            knowledgeBaseId=kb_id, dataSourceId=ds_id, ingestionJobId=job_id
        )["ingestionJob"]
        return response(200, {
            "job_id": job_id,
            "status": job.get("status", "UNKNOWN"),
            "statistics": job.get("statistics") or {},
        })
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
            return response(404, {"error": "Sync job not found."})
        log.warning("Could not read sync job %s: %s", job_id, exc)
        return response(503, {"error": "Could not check Knowledge Base sync status."})
    except STORAGE_ERRORS:
        log.warning("Could not read sync job %s", job_id, exc_info=True)
        return response(503, {"error": "Could not check Knowledge Base sync status."})


def handler(event, context):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not claims.get("sub"):
        return response(401, {"error": "Sign in to continue."})

    route_key = event.get("routeKey") or ""
    if route_key == "GET /api/docs/download" or (
        not route_key and (event.get("rawPath") == "/api/docs/download")
    ):
        return _handle_download(event)

    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        # HTTP API serializes list claims, e.g. "[faculty staff]".
        groups = re.split(r'[\s,"]+', groups.strip("[]"))
    if not isinstance(groups, list) or "staff" not in groups:
        return response(403, {"error": "Staff membership is required."})

    if route_key == "GET /api/docs/sync-status" or (
        not route_key and (event.get("rawPath") == "/api/docs/sync-status")
    ):
        return _handle_sync_status(event)

    try:
        raw_body = event.get("body") or "{}"
        data = json.loads(base64.b64decode(raw_body) if event.get("isBase64Encoded") else raw_body)
        if not isinstance(data, dict):
            raise ValueError
        filename = data["filename"]
        if (not isinstance(filename, str)
                or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.(md|txt|pdf|pptx)", filename, re.I)
                or len(filename.encode()) > 255):
            raise ValueError

        ext = Path(filename).suffix.lower()
        out_filename = filename if ext == ".md" else f"{Path(filename).stem}.md"
        if len(out_filename.encode()) > 255:
            raise ValueError

        user_title = data.get("title")
        if user_title is not None:
            if not isinstance(user_title, str):
                raise ValueError
            user_title = " ".join(user_title.split()).strip()

        user_url = data.get("authority_url")
        if user_url is not None:
            if not isinstance(user_url, str):
                raise ValueError
            user_url = user_url.strip()
            if user_url and not re.match(r"^https://\S+$", user_url):
                raise ValueError

        user_doc_type = data.get("doc_type")
        if user_doc_type is not None:
            if not isinstance(user_doc_type, str) or user_doc_type not in VALID_DOC_TYPES:
                raise ValueError

        auto_metadata = bool(data.get("auto_metadata", False))
        header = ""

        if ext in {".md", ".txt"}:
            content = data.get("content")
            if not isinstance(content, str):
                raise ValueError
            limit = MAX_BYTES if ext == ".md" else MAX_BINARY_BYTES
            if len(content.encode("utf-8")) > limit:
                label = "1 MiB" if ext == ".md" else "5 MiB"
                return response(413, {"error": f"Choose a file up to {label}."})
            content = content.removeprefix("\ufeff")
            original_bytes = content.encode("utf-8")
            match = HEADER.match(content) if ext == ".md" else None
            body = content[match.end():] if match else content
            header = match.group(1) if match else ""
            sample = body[:SAMPLE_MAX_CHARS]
        else:
            b64 = data.get("content_base64")
            if not isinstance(b64, str) or not b64:
                raise ValueError
            try:
                raw_file = base64.b64decode(b64, validate=True)
            except (binascii.Error, ValueError):
                raise ValueError
            if len(raw_file) > MAX_BINARY_BYTES:
                return response(413, {"error": "Choose a PDF or PPTX file up to 5 MiB."})
            original_bytes = raw_file
            try:
                body, sample = _extract_pdf_bytes(raw_file) if ext == ".pdf" else _extract_pptx_bytes(raw_file)
            except Exception as exc:
                log.warning("Could not extract text from %s: %s", filename, exc)
                return response(400, {"error": "Could not extract text from that file (images and scanned PDFs are unsupported)."})

        if not body.strip():
            return response(400, {"error": "The document body is empty."})

        attributes = attributes_for(out_filename, header)
        had_header_title = bool(re.search(r"(?:^|\|\s*)title\s*:", header))
        if auto_metadata and not header:
            _apply_draft(attributes, _draft_metadata(filename, sample), had_header_title)
        if user_title:
            attributes["title"] = user_title
        if user_url:
            attributes["source_url"] = user_url
        elif ext in {".pdf", ".pptx"} and "source_url" not in attributes:
            attributes["source_url"] = f"/api/docs/download?file={quote(f'staff-{filename}', safe='')}"
        if user_doc_type:
            attributes["doc_type"] = user_doc_type

        metadata = json.dumps({"metadataAttributes": attributes}, ensure_ascii=False, sort_keys=True).encode()
        if len(metadata) > 10 * 1024:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return response(400, {"error": "Check the filename, file content and metadata."})

    try:
        s3 = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3,
                                              retries={"total_max_attempts": 2}))
        res = save_pair(s3, os.environ["DOCUMENTS_BUCKET"], out_filename, body.encode("utf-8"), metadata)
        if res["statusCode"] == 200:
            if ext in {".pdf", ".pptx"}:
                try:
                    s3.put_object(
                        Bucket=os.environ["DOCUMENTS_BUCKET"],
                        Key=f"originals/staff-{filename}",
                        Body=original_bytes,
                        ContentType=CONTENT_TYPES.get(ext, "application/octet-stream"),
                    )
                except STORAGE_ERRORS:
                    log.warning("Could not save original file originals/staff-%s", filename)
            sync_info = _start_sync()
            if sync_info:
                payload = json.loads(res["body"])
                payload.update(sync_info)
                res = response(200, payload)
        return res
    except STORAGE_ERRORS:
        log.exception("Could not confirm staff upload")
        return response(503, {"error": "Could not confirm upload. Try again before syncing."})
