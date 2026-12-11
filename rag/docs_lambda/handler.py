"""Authorize staff uploads and prepare the S3 objects for a manual KB sync."""
import base64
import json
import os
import re

import boto3
from botocore.config import Config
from markdown_metadata import attributes_for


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
        filename, header, checksum = data["filename"], data["header"], data["checksum"]
        if (not isinstance(filename, str) or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.md", filename, re.I)
                or len(filename.encode()) > 255 or not isinstance(header, str)):
            raise ValueError
        digest = base64.b64decode(checksum, validate=True)
        if len(digest) != 32 or base64.b64encode(digest).decode() != checksum:
            raise ValueError
        attributes = attributes_for(filename, header)
        metadata = json.dumps({"metadataAttributes": attributes}, ensure_ascii=False, sort_keys=True).encode()
        if len(metadata) > 10 * 1024:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return response(400, {"error": "Check the Markdown filename, metadata and content checksum."})

    key = f"documents/staff-{filename}"
    bucket = os.environ["DOCUMENTS_BUCKET"]
    region = os.environ["AWS_REGION"]
    s3 = boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                      config=Config(signature_version="s3v4"))
    s3.put_object(Bucket=bucket, Key=key + ".metadata.json", Body=metadata, ContentType="application/json")
    content_type = "text/markdown; charset=utf-8"
    url = s3.generate_presigned_url("put_object", ExpiresIn=300, Params={
        "Bucket": bucket, "Key": key, "ContentType": content_type, "ChecksumSHA256": checksum,
    })
    return response(200, {"url": url, "headers": {"Content-Type": content_type, "x-amz-checksum-sha256": checksum}})
