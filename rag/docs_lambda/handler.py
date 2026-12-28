"""HTTP entry point for staff uploads, sync status and document downloads."""
import base64
import json
import logging
import os
import re
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

if __package__:
    from . import batches
    from .document_processor import STORAGE_ERRORS, DocumentError, process_document
else:
    import batches
    from document_processor import STORAGE_ERRORS, DocumentError, process_document

log = logging.getLogger(__name__)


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


def response(status, payload):
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps(payload, ensure_ascii=False)}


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

    if route_key in {"POST /api/docs/batches", "GET /api/docs/batches/{id}"}:
        try:
            if route_key.startswith("GET"):
                return response(*batches.status(claims["sub"], event["pathParameters"]["id"]))
            body = event["body"]
            data = json.loads(base64.b64decode(body) if event.get("isBase64Encoded") else body)
            return response(201, batches.create(claims["sub"], data))
        except (ValueError, KeyError, TypeError):
            return response(400, {"error": "Check the ZIP filename, size, checksum and settings."})
        except STORAGE_ERRORS:
            log.exception("Batch API failed")
            return response(503, {"error": "Batch service unavailable. Try again."})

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
        if not isinstance(filename, str):
            raise ValueError
        if Path(filename).suffix.lower() in {".md", ".txt"}:
            if not isinstance(data.get("content"), str):
                raise ValueError
            raw = data["content"].encode("utf-8")
        else:
            if not isinstance(data.get("content_base64"), str) or not data["content_base64"]:
                raise ValueError
            raw = base64.b64decode(data["content_base64"], validate=True)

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

    except (ValueError, KeyError, TypeError):
        return response(400, {"error": "Check the filename, file content and metadata."})

    try:
        result = process_document(
            filename, raw, doc_type=data.get("doc_type"),
            auto_metadata=bool(data.get("auto_metadata")),
            title=user_title, authority_url=user_url,
        )
    except DocumentError as exc:
        return response(exc.code, {"error": str(exc)})
    except UnicodeError:
        return response(400, {"error": "Check the filename and metadata encoding."})

    result.update(_start_sync())
    return response(200, result)
