import base64
import hashlib
import io
import json
import os
import unittest
import zipfile
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import boto3
from botocore.exceptions import ClientError
from moto import mock_aws

from rag.docs_lambda import batches, handler, zip_tasks


class ZipBatches(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock_aws())
        self.enterContext(patch.dict(os.environ, AWS_DEFAULT_REGION="eu-north-1", AWS_REGION="eu-north-1",
                                     DOCUMENTS_BUCKET="documents", UPLOAD_JOBS="jobs",
                                     WORKFLOW_ARN="workflow", KNOWLEDGE_BASE_ID="kb", DATA_SOURCE_ID="ds"))
        boto3.resource("dynamodb").create_table(
            TableName="jobs", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "batch_id", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "batch_id", "KeyType": "HASH"}])
        self.s3 = boto3.client("s3")
        self.s3.create_bucket(Bucket="documents", CreateBucketConfiguration={"LocationConstraint": "eu-north-1"})
        self.sfn, self.bedrock = Mock(), Mock()
        self.sfn.start_execution.return_value = {"executionArn": "execution"}
        clients = {"stepfunctions": self.sfn, "bedrock-agent": self.bedrock}
        real = boto3.client

        def client(service, **kwargs):
            return clients.get(service) or real(service, **kwargs)

        self.enterContext(patch.object(boto3, "client", side_effect=client))

    def request(self, payload=None, batch_id=None, owner="staff1", groups="staff"):
        claims = {"sub": owner, "cognito:groups": groups}
        event = {"requestContext": {"authorizer": {"jwt": {"claims": claims}}},
                 "routeKey": "GET /api/docs/batches/{id}" if batch_id else "POST /api/docs/batches",
                 "pathParameters": {"id": batch_id}, "body": json.dumps(payload)}
        res = handler.handler(event, None)
        return res["statusCode"], json.loads(res["body"])

    def stage(self, data):
        digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
        code, signed = self.request({"filename": "slides.zip", "size_bytes": len(data),
                                     "checksum_sha256": digest, "doc_type": "educational"})
        self.assertEqual(code, 201, signed)
        batch_id = signed["batch_id"]
        key = f"staging/{batch_id}/archive.zip"
        url = urlparse(signed["url"])
        self.assertTrue(url.path.endswith(key))
        headers = parse_qs(url.query)["X-Amz-SignedHeaders"][0].split(";")
        self.assertTrue({"content-length", "if-none-match", "x-amz-checksum-sha256"} <= set(headers))
        self.s3.put_object(Bucket="documents", Key=key, Body=data, ChecksumAlgorithm="SHA256", ChecksumSHA256=digest)
        self.event = {"detail": {"bucket": {"name": "documents"}, "object": {"key": key}}}
        return batch_id

    def test_staff_only_and_owner_isolation(self):
        self.assertEqual(self.request({}, groups="student")[0], 403)
        self.assertEqual(self.request({})[0], 400)
        batch_id = self.stage(b"broken")
        self.assertEqual(self.request(batch_id=batch_id, groups="student")[0], 403)
        self.assertEqual(self.request(batch_id=batch_id, owner="other")[0], 404)
        self.assertTrue(zip_tasks.extract({"batch_id": batch_id}, None)["invalid"])
        self.assertEqual(self.request(batch_id=batch_id)[1]["status"], "FAILED")
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_partial_batch_duplicate_delivery_and_one_sync(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            archive.writestr("one.md", "first")
            archive.writestr("two.txt", "")
        batch = self.stage(buf.getvalue())
        batches.start(self.event, None)
        self.sfn.start_execution.assert_called_once_with(
            stateMachineArn="workflow", name=batch, input=json.dumps({"batch_id": batch}))
        self.sfn.start_execution.side_effect = ClientError({"Error": {"Code": "ExecutionAlreadyExists"}}, "StartExecution")
        batches.start(self.event, None)
        manifest = zip_tasks.extract({"batch_id": batch}, None)
        first, second = manifest["files"]
        self.assertEqual(zip_tasks.process(dict(manifest, file=first), None), "saved")
        with patch.object(zip_tasks, "process_document") as save:
            self.assertEqual(zip_tasks.process(dict(manifest, file=first), None), "saved")
            save.assert_not_called()
        self.assertEqual(zip_tasks.process(dict(manifest, file=second), None), "rejected")
        self.bedrock.start_ingestion_job.assert_not_called()
        self.bedrock.start_ingestion_job.return_value = {"ingestionJob": {"ingestionJobId": "abc"}}
        args = {"batch_id": batch, "summary": {"has_rejected": True}}
        self.assertEqual(zip_tasks.sync(args, None), "WAIT")
        self.bedrock.get_ingestion_job.return_value = {"ingestionJob": {"status": "IN_PROGRESS"}}
        self.assertEqual(zip_tasks.sync(args, None), "WAIT")
        self.bedrock.get_ingestion_job.return_value = {"ingestionJob": {"status": "COMPLETE"}}
        self.assertEqual(zip_tasks.sync(args, None), "PARTIAL_SUCCESS")
        self.bedrock.start_ingestion_job.assert_called_once_with(
            knowledgeBaseId="kb", dataSourceId="ds", clientToken=batch)
        status = self.request(batch_id=batch)[1]
        self.assertEqual(status["status"], "PARTIAL_SUCCESS")
        self.assertEqual(len(status["files"]), 2)
        self.assertNotIn("owner", status)

    def test_busy_then_lost_response_reuses_token(self):
        batch = self.stage(b"fixture")
        batches.update(batch, status="PROCESSING", total=1, results={"0": {"status": "saved"}})
        args = {"batch_id": batch, "summary": {"has_rejected": False}}
        self.bedrock.start_ingestion_job.side_effect = [
            ClientError({"Error": {"Code": "ConflictException"}}, "StartIngestionJob"),
            TimeoutError(), {"ingestionJob": {"ingestionJobId": "abc"}}]
        self.assertEqual(zip_tasks.sync(args, None), "WAIT")
        with self.assertRaises(TimeoutError):
            zip_tasks.sync(args, None)
        self.assertEqual(zip_tasks.sync(args, None), "WAIT")
        self.assertEqual([call.kwargs["clientToken"] for call in self.bedrock.start_ingestion_job.call_args_list],
                         [batch] * 3)
        self.bedrock.get_ingestion_job.return_value = {"ingestionJob": {"status": "FAILED"}}
        self.assertEqual(zip_tasks.sync(args, None), "SYNC_FAILED")

    def test_unfinished_write_blocks_ingestion(self):
        batch = self.stage(b"fixture")
        batches.update(batch, status="PROCESSING", total=2,
                       results={"0": {"status": "saved"}, "1": {"status": "processing"}})
        self.assertEqual(zip_tasks.sync({"batch_id": batch}, None), "NEEDS_RECOVERY")
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_checksum_mismatch_does_not_start_execution(self):
        batch = self.stage(b"fixture")
        batches.update(batch, checksum="different")
        batches.start(self.event, None)
        self.sfn.start_execution.assert_not_called()
        self.assertEqual(batches.read(batch)["status"], "FAILED")

    def test_aborted_execution_and_late_sync_completion(self):
        batch = self.stage(b"fixture")
        batches.update(batch, status="SYNCING", execution_arn="execution", ingestion_job_id="abc")
        self.sfn.describe_execution.return_value = {"status": "ABORTED"}
        self.bedrock.get_ingestion_job.return_value = {"ingestionJob": {"status": "IN_PROGRESS"}}
        self.assertEqual(self.request(batch_id=batch)[1]["status"], "SYNC_UNCONFIRMED")
        self.bedrock.get_ingestion_job.return_value = {"ingestionJob": {"status": "COMPLETE"}}
        self.assertEqual(self.request(batch_id=batch)[1]["status"], "COMPLETED")
        self.bedrock.start_ingestion_job.assert_not_called()
