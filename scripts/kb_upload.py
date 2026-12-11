#!/usr/bin/env python3
"""Upload rag/documents/*.md to the Knowledge Base bucket and sync the Knowledge Base.

Each document starts with a header comment such as
    <!-- title: ... | authority_url: https://... | current_status: current | ... -->
The header is removed from the uploaded text (so it is not embedded as content) and
its useful fields are written to <name>.md.metadata.json, which Bedrock stores with
every chunk of that document.

This changes the shared dev Knowledge Base for everyone: run it from an up-to-date main.

    python scripts/kb_upload.py            # upload, sync, wait
    python scripts/kb_upload.py --dry-run  # show what would be uploaded
    python scripts/kb_upload.py --no-sync  # upload only
"""

import argparse
import json
import sys
import time
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rag" / "docs_lambda"))
from markdown_metadata import HEADER, attributes_for

REGION = "eu-north-1"
DOCUMENTS_DIR = Path(__file__).resolve().parents[1] / "rag" / "documents"
PREFIX = "documents/"


def stack_outputs() -> dict:
    cfn = boto3.client("cloudformation", region_name=REGION)
    stack = cfn.describe_stacks(StackName="RagKbStack-dev")["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}


def prepare(path: Path) -> tuple[str, dict]:
    """Return the document text without its header, and its metadata attributes."""
    text = path.read_text(encoding="utf-8")
    match = HEADER.match(text)
    header = match.group(1) if match else ""
    return text[match.end():] if match else text, attributes_for(path.name, header)


def sync(outputs: dict) -> int:
    agent = boto3.client("bedrock-agent", region_name=REGION)
    kb_id, ds_id = outputs["KnowledgeBaseId"], outputs["DataSourceId"]
    job = agent.start_ingestion_job(knowledgeBaseId=kb_id, dataSourceId=ds_id)["ingestionJob"]
    print(f"Sync started: {job['ingestionJobId']}")
    while job["status"] in ("STARTING", "IN_PROGRESS", "STOPPING"):
        time.sleep(5)
        job = agent.get_ingestion_job(
            knowledgeBaseId=kb_id, dataSourceId=ds_id, ingestionJobId=job["ingestionJobId"]
        )["ingestionJob"]
        print(f"  {job['status']}")
    print(json.dumps(job.get("statistics", {}), indent=2))
    for reason in job.get("failureReasons", []):
        print(f"FAILURE: {reason}", file=sys.stderr)
    return 0 if job["status"] == "COMPLETE" and not job.get("failureReasons") else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print the metadata, upload nothing")
    parser.add_argument("--no-sync", action="store_true", help="upload without starting a sync")
    args = parser.parse_args()

    files = sorted(p for p in DOCUMENTS_DIR.glob("*.md") if p.name != "README.md")
    if any(p.name.lower().startswith("staff-") for p in files):
        print("The staff- filename prefix is reserved for browser uploads.", file=sys.stderr)
        return 1
    if not files:
        print(f"No documents in {DOCUMENTS_DIR}", file=sys.stderr)
        return 1

    prepared = {p.name: prepare(p) for p in files}
    if args.dry_run:
        for name, (text, attributes) in prepared.items():
            print(f"{name}  ({len(text)} chars)")
            print(json.dumps(attributes, ensure_ascii=False, indent=2))
        return 0

    outputs = stack_outputs()
    bucket = outputs["DocumentsBucketName"]
    s3 = boto3.client("s3", region_name=REGION)

    uploaded = set()
    for name, (text, attributes) in prepared.items():
        key = PREFIX + name
        s3.put_object(Bucket=bucket, Key=key, Body=text.encode("utf-8"),
                      ContentType="text/markdown; charset=utf-8")
        s3.put_object(Bucket=bucket, Key=key + ".metadata.json",
                      Body=json.dumps({"metadataAttributes": attributes}, ensure_ascii=False).encode("utf-8"),
                      ContentType="application/json")
        uploaded |= {key, key + ".metadata.json"}
        print(f"uploaded {key}")

    # Remove documents that were deleted locally, so the sync drops them too.
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=PREFIX):
        for obj in page.get("Contents", []):
            name = obj["Key"].removeprefix(PREFIX)
            if ("/" not in name and not name.startswith("staff-")
                    and name.endswith((".md", ".md.metadata.json")) and obj["Key"] not in uploaded):
                s3.delete_object(Bucket=bucket, Key=obj["Key"])
                print(f"deleted {obj['Key']}")

    return 0 if args.no_sync else sync(outputs)


if __name__ == "__main__":
    sys.exit(main())
