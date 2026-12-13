"""Save a staff Markdown document and its citation metadata in one request."""
import base64
import json
import logging
import os
import re
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

if __package__:
    from .markdown_metadata import HEADER, attributes_for
else:  # Lambda deployment package
    from markdown_metadata import HEADER, attributes_for

MAX_BYTES = 1024 * 1024
STORAGE_ERRORS = (BotoCoreError, ClientError, OSError)
log = logging.getLogger(__name__)


def snapshot(s3, bucket, key):
    # A missing GetObject may return 403 with prefix-scoped ListBucket access.
    entries = s3.list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1).get("Contents", [])
    if not entries or entries[0]["Key"] != key:
        return None
    obj = s3.get_object(Bucket=bucket, Key=key)
    return {"ContentType": obj["ContentType"], "Body": obj["Body"].read()}


def save_pair(s3, bucket, filename, body, metadata):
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
    return response(200, {"filename": filename})


def response(status, payload):
    return {"statusCode": status, "headers": {"content-type": "application/json", "cache-control": "no-store"},
            "body": json.dumps(payload)}


def handler(event, context):
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not claims.get("sub"):
        return response(401, {"error": "Sign in to upload."})
    groups = claims.get("cognito:groups", [])
    if isinstance(groups, str):
        # HTTP API serializes list claims, e.g. "[faculty staff]".
        groups = re.split(r'[\s,"]+', groups.strip("[]"))
    if not isinstance(groups, list) or "staff" not in groups:
        return response(403, {"error": "Staff membership is required."})

    try:
        data = json.loads(event["body"])
        filename, content = data["filename"], data["content"]
        if (not isinstance(filename, str) or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.md", filename, re.I)
                or len(filename.encode()) > 255 or not isinstance(content, str)):
            raise ValueError
        if len(content.encode("utf-8")) > MAX_BYTES:
            return response(413, {"error": "Choose a Markdown file up to 1 MiB."})
        content = content.removeprefix("\ufeff")
        match = HEADER.match(content)
        body = content[match.end():] if match else content
        if not body.strip():
            return response(400, {"error": "The document body is empty."})
        header = match.group(1) if match else ""
        attributes = attributes_for(filename, header)
        metadata = json.dumps({"metadataAttributes": attributes}, ensure_ascii=False, sort_keys=True).encode()
        if len(metadata) > 10 * 1024:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return response(400, {"error": "Check the Markdown filename, content and metadata."})

    try:
        s3 = boto3.client("s3", config=Config(connect_timeout=2, read_timeout=3,
                                              retries={"total_max_attempts": 2}))
        return save_pair(s3, os.environ["DOCUMENTS_BUCKET"], filename, body.encode(), metadata)
    except STORAGE_ERRORS:
        log.exception("Could not confirm staff upload")
        return response(503, {"error": "Could not confirm upload. Try again before syncing."})
