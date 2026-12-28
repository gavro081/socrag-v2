"""Staff batch API and S3 event entry point. Only the starter can begin executions."""
import base64
import json
import os
import re
import time
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

if __package__:
    from .document_processor import VALID_DOC_TYPES
    from .zip_extractor import MAX_ARCHIVE_BYTES
else:
    from document_processor import VALID_DOC_TYPES
    from zip_extractor import MAX_ARCHIVE_BYTES

PENDING = "PENDING_UPLOAD"
ACTIVE = (PENDING, "PROCESSING", "SYNCING")


def table():
    return boto3.resource("dynamodb").Table(os.environ["UPLOAD_JOBS"])


def read(batch_id):
    return table().get_item(Key={"batch_id": batch_id}, ConsistentRead=True).get("Item")


def update(batch_id, **fields):
    names = {f"#{k}": k for k in fields}
    table().update_item(
        Key={"batch_id": batch_id}, ConditionExpression="attribute_exists(batch_id)",
        UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in fields),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues={f":{k}": v for k, v in fields.items()},
    )


def create(owner, data):
    name, size = data["filename"], data["size_bytes"]
    checksum, mode = data["checksum_sha256"], data["doc_type"]
    auto = data.get("auto_metadata", False)
    if (not isinstance(name, str) or not re.fullmatch(r"[^/\\:\x00-\x1f\x7f]+\.zip", name, re.I)
            or len(name.encode()) > 255 or type(size) is not int or not 0 < size <= MAX_ARCHIVE_BYTES
            or mode not in VALID_DOC_TYPES or type(auto) is not bool
            or not isinstance(checksum, str) or len(base64.b64decode(checksum, validate=True)) != 32):
        raise ValueError

    batch_id = str(uuid.uuid4())
    key = f"staging/{batch_id}/archive.zip"
    region = os.environ["AWS_REGION"]
    s3 = boto3.client("s3", region_name=region, endpoint_url=f"https://s3.{region}.amazonaws.com",
                      config=Config(signature_version="s3v4"))
    url = s3.generate_presigned_url("put_object", ExpiresIn=300, Params={
        "Bucket": os.environ["DOCUMENTS_BUCKET"], "Key": key, "ContentLength": size,
        "ChecksumAlgorithm": "SHA256", "ChecksumSHA256": checksum,
        "IfNoneMatch": "*", "ContentType": "application/zip",
    })
    now = int(time.time())
    table().put_item(ConditionExpression="attribute_not_exists(batch_id)", Item={
        "batch_id": batch_id, "owner": owner, "filename": name, "archive_key": key,
        "size_bytes": size, "checksum": checksum, "doc_type": mode, "auto_metadata": auto,
        "created_at": now, "expires_at": now + 7 * 86400, "status": PENDING, "results": {},
    })
    return {"batch_id": batch_id, "url": url, "headers": {
        "Content-Type": "application/zip", "If-None-Match": "*",
        "x-amz-sdk-checksum-algorithm": "SHA256", "x-amz-checksum-sha256": checksum,
    }}


def status(owner, batch_id):
    job = read(batch_id) if batch_id else None
    if not job or job["owner"] != owner:
        return 404, {"error": "Batch not found."}
    state = job["status"]
    age = time.time() - int(job["created_at"])
    if state in ACTIVE and job.get("execution_arn"):
        execution = boto3.client("stepfunctions").describe_execution(executionArn=job["execution_arn"])
        if execution["status"] in ("ABORTED", "FAILED", "TIMED_OUT"):
            # Re-read in case the last task updated DynamoDB between the two requests.
            job = read(batch_id)
            state = job["status"]
            if state in ACTIVE:
                state = "SYNC_UNCONFIRMED" if state == "SYNCING" else "NEEDS_RECOVERY"
    if state == PENDING and age > 900:
        state = "EXPIRED"
    elif state in ACTIVE and age > 3600:
        state = "SYNC_UNCONFIRMED" if state == "SYNCING" else "NEEDS_RECOVERY"
    if state == "SYNC_UNCONFIRMED" and job.get("ingestion_job_id"):
        ingestion = boto3.client("bedrock-agent").get_ingestion_job(
            knowledgeBaseId=os.environ["KNOWLEDGE_BASE_ID"], dataSourceId=os.environ["DATA_SOURCE_ID"],
            ingestionJobId=job["ingestion_job_id"])["ingestionJob"]
        state = ingestion_status(ingestion, any(f["status"] == "rejected" for f in job["results"].values()))
        if state == "WAIT":
            state = "SYNC_UNCONFIRMED"
        elif state in ("COMPLETED", "PARTIAL_SUCCESS"):
            job.pop("error", None)
    return 200, {"batch_id": batch_id, "filename": job["filename"], "status": state,
                 "total": int(job.get("total", 0)), "files": [job["results"][k] for k in sorted(job["results"])],
                 "error": job.get("error"), "ingestion_job_id": job.get("ingestion_job_id")}


def ingestion_status(ingestion, has_rejected):
    if ingestion["status"] in ("STARTING", "IN_PROGRESS", "STOPPING"):
        return "WAIT"
    if ingestion["status"] != "COMPLETE" or ingestion.get("statistics", {}).get("numberOfDocumentsFailed"):
        return "SYNC_FAILED"
    return "PARTIAL_SUCCESS" if has_rejected else "COMPLETED"


def start(event, context):
    detail = event["detail"]
    bucket, key = detail["bucket"]["name"], detail["object"]["key"]
    match = re.fullmatch(r"staging/([0-9a-f-]{36})/archive\.zip", key)
    if not match or bucket != os.environ["DOCUMENTS_BUCKET"]:
        return
    batch_id = match[1]
    job = read(batch_id)
    if not job or job["archive_key"] != key or job["status"] != PENDING:
        return
    if time.time() - int(job["created_at"]) > 900:
        return
    head = boto3.client("s3").head_object(Bucket=bucket, Key=key, ChecksumMode="ENABLED")
    if head["ContentLength"] != job["size_bytes"] or head.get("ChecksumSHA256") != job["checksum"]:
        update(batch_id, status="FAILED", error="Archive size or checksum mismatch.")
        return
    try:
        result = boto3.client("stepfunctions").start_execution(
            stateMachineArn=os.environ["WORKFLOW_ARN"], name=batch_id,
            input=json.dumps({"batch_id": batch_id}),
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ExecutionAlreadyExists":
            return
        raise  # Allow asynchronous Lambda retries with the same execution name.
    update(batch_id, execution_arn=result["executionArn"])
