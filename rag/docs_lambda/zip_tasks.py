"""Internal Step Functions tasks. Only references and short results cross state boundaries."""
import os
import time

import boto3
from botocore.exceptions import ClientError

if __package__:
    from .batches import ingestion_status, read, table, update
    from .document_processor import DocumentError, process_document
    from .zip_extractor import MAX_ARCHIVE_BYTES, extract_documents
else:
    from batches import ingestion_status, read, table, update
    from document_processor import DocumentError, process_document
    from zip_extractor import MAX_ARCHIVE_BYTES, extract_documents


def extract(event, context):
    batch_id = event["batch_id"]
    job = read(batch_id)
    bucket = os.environ["DOCUMENTS_BUCKET"]
    s3 = boto3.client("s3")
    body = s3.get_object(Bucket=bucket, Key=job["archive_key"])["Body"]
    try:
        documents = extract_documents(body.read(MAX_ARCHIVE_BYTES + 1))
    except DocumentError as exc:
        update(batch_id, status="FAILED", error=str(exc))
        return {"batch_id": batch_id, "invalid": True}
    files = []
    for index, (name, raw) in enumerate(documents):
        key = f"processing/{batch_id}/{index}/{name}"
        s3.put_object(Bucket=bucket, Key=key, Body=raw)
        files.append({"id": str(index), "filename": name, "key": key})
    update(batch_id, status="PROCESSING", total=len(files))
    return {"batch_id": batch_id, "files": files, "doc_type": job["doc_type"],
            "auto_metadata": job["auto_metadata"], "invalid": False}


def process(event, context):
    batch_id, file = event["batch_id"], event["file"]
    file_id, filename = file["id"], file["filename"]
    if file["key"] != f"processing/{batch_id}/{file_id}/{filename}":
        raise ValueError("Unexpected staging key")
    bucket = os.environ["DOCUMENTS_BUCKET"]
    raw = boto3.client("s3").get_object(Bucket=bucket, Key=file["key"])["Body"].read()

    # Claim before publishing. Replaying a task after a timeout must never overwrite
    # a later upload. An unfinished claim needs investigation, not a blind retry.
    jobs = table()
    target = {"Key": {"batch_id": batch_id},
              "ExpressionAttributeNames": {"#results": "results", "#id": file_id}}
    try:
        jobs.update_item(**target, UpdateExpression="SET #results.#id = :claim",
                         ConditionExpression="attribute_exists(batch_id) AND attribute_not_exists(#results.#id)",
                         ExpressionAttributeValues={":claim": {"filename": filename, "status": "processing"}})
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        previous = read(batch_id)["results"][file_id]["status"]
        return "needs_recovery" if previous == "processing" else previous

    result = {"filename": filename, "status": "saved"}
    try:
        process_document(filename, raw, doc_type=event["doc_type"], auto_metadata=event["auto_metadata"])
    except DocumentError as exc:
        safe = exc.code in (400, 413) or exc.restored
        result.update(status="rejected" if safe else "needs_recovery", error=str(exc))
    target["ExpressionAttributeNames"]["#status"] = "status"
    jobs.update_item(**target, UpdateExpression="SET #results.#id = :result",
                     ConditionExpression="#results.#id.#status = :processing",
                     ExpressionAttributeValues={":result": result, ":processing": "processing"})
    return result["status"]


def sync(event, context):
    """Advance ingestion by one operation. The workflow owns the wait between calls."""
    batch_id = event["batch_id"]
    job = read(batch_id)
    if job["status"] not in ("PROCESSING", "SYNCING"):
        return job["status"]
    outcomes = [file["status"] for file in job["results"].values()]
    if len(outcomes) != job["total"] or not set(outcomes) <= {"saved", "rejected"} or "saved" not in outcomes:
        update(batch_id, status="NEEDS_RECOVERY", error="Incomplete file results. Check storage before syncing.")
        return "NEEDS_RECOVERY"
    started = int(job.get("sync_started", time.time()))
    if time.time() - started >= 1800:
        update(batch_id, status="SYNC_UNCONFIRMED", error="Sync timed out. Check Bedrock before retrying.")
        return "SYNC_UNCONFIRMED"
    client = boto3.client("bedrock-agent")
    ids = {"knowledgeBaseId": os.environ["KNOWLEDGE_BASE_ID"], "dataSourceId": os.environ["DATA_SOURCE_ID"]}
    if "ingestion_job_id" not in job:
        update(batch_id, status="SYNCING", sync_started=started)
        try:
            ingestion = client.start_ingestion_job(**ids, clientToken=batch_id)["ingestionJob"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConflictException":
                return "WAIT"
            raise
        update(batch_id, ingestion_job_id=ingestion["ingestionJobId"])
        return "WAIT"

    ingestion = client.get_ingestion_job(**ids, ingestionJobId=job["ingestion_job_id"])["ingestionJob"]
    outcome = ingestion_status(ingestion, event["summary"]["has_rejected"])
    if outcome == "WAIT":
        return "WAIT"
    if outcome == "SYNC_FAILED":
        update(batch_id, status="SYNC_FAILED", error="Bedrock could not index all documents.")
        return "SYNC_FAILED"
    update(batch_id, status=outcome)
    return outcome


def finish(event, context):
    update(event["batch_id"], status=event["status"], error=event["error"])
    return event["status"]
