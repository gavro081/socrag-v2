import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
from moto import mock_aws

from scripts import kb_upload
from rag.docs_lambda import handler


class StaffUploads(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(kb_upload, "DOCUMENTS_DIR", self.root))
        self.enterContext(patch.object(sys, "argv", ["kb_upload.py", "--no-sync"]))
        self.outputs = self.enterContext(patch.object(kb_upload, "stack_outputs", return_value={"DocumentsBucketName": "test"}))
        self.enterContext(mock_aws())
        self.s3 = boto3.client("s3", region_name="eu-north-1")
        self.s3.create_bucket(Bucket="test", CreateBucketConfiguration={"LocationConstraint": "eu-north-1"})
        self.enterContext(patch.object(boto3, "client", return_value=self.s3))
        self.enterContext(patch.dict(os.environ, DOCUMENTS_BUCKET="test", AWS_REGION="eu-north-1"))

    def test_cleanup_ownership(self):
        self.put = self.enterContext(patch.object(self.s3, "put_object"))
        (self.root / "current.md").write_text("Current")
        names = ["current.md", "deleted.md", "staff-a.md"]
        keys = ["documents/" + name + suffix for name in names for suffix in ("", ".metadata.json")]
        paginator = Mock()
        paginator.paginate.return_value = [{"Contents": [{"Key": key} for key in keys]}]
        with patch.object(self.s3, "get_paginator", return_value=paginator), patch.object(self.s3, "delete_object") as delete:
            self.assertEqual(kb_upload.main(), 0)
            self.assertEqual([c.kwargs["Key"] for c in delete.call_args_list], keys[2:4])
        (self.root / "staff-a.md").touch()
        self.put.reset_mock()
        self.assertEqual(kb_upload.main(), 1)
        self.put.assert_not_called()
        self.outputs.assert_called_once()

    key = "documents/staff-правилник.md"
    sidecar = key + ".metadata.json"
    lock = "upload-locks/staff-правилник.md"

    def request(self, groups="staff", **overrides):
        data = {"filename": "правилник.md", "content": "body"}
        claims = {"sub": "user", "cognito:groups": groups}
        return handler.handler({"requestContext": {"authorizer": {"jwt": {"claims": claims}}},
                                "body": json.dumps(data | overrides)}, None)

    def objects(self):
        return {obj["Key"]: self.s3.get_object(Bucket="test", Key=obj["Key"])["Body"].read()
                for obj in self.s3.list_objects_v2(Bucket="test").get("Contents", [])}

    def test_authorization_and_invalid_requests(self):
        self.assertEqual(handler.handler({}, None)["statusCode"], 401)
        self.assertEqual(self.request("[student ex-staff]")["statusCode"], 403)
        for fields in ({"filename": "../doc.md"}, {"filename": "x.pdf"}, {"content": None},
                       {"content": "<!-- title: only -->\n "}, {"content": "<!-- title: " + "x"*10240 + " -->text"}):
            self.assertEqual(self.request(["staff"], **fields)["statusCode"], 400)
        self.assertEqual(self.request(content="а" * 524289)["statusCode"], 413)
        self.assertEqual(self.objects(), {})

    def test_citation_retry_and_replacement(self):
        text = "<!-- title: Правилник | authority_url: https://example.org/doc.pdf | current_status: historical -->\nТекст"
        source = self.root / "правилник.md"
        source.write_text(text, encoding="utf-8")
        for _ in range(2):
            res = self.request("[faculty staff]", content=text)
            self.assertEqual(res["statusCode"], 200)
            self.assertEqual(json.loads(res["body"]), {"filename": source.name})
            saved = self.objects()
            self.assertEqual(set(saved), {self.key, self.sidecar})
            self.assertEqual(saved[self.key].decode(), "Текст")
            self.assertEqual(json.loads(saved[self.sidecar])["metadataAttributes"], kb_upload.prepare(source)[1])
        self.assertEqual(self.request()["statusCode"], 200)
        saved = self.objects()
        self.assertEqual(saved[self.key], b"body")
        self.assertEqual(json.loads(saved[self.sidecar])["metadataAttributes"], {"title": "правилник"})

    def test_failed_write_restores_new_and_existing_pairs(self):
        put = self.s3.put_object
        for existing in (False, True):
            if existing:
                self.assertEqual(self.request()["statusCode"], 200)
            before = self.objects()
            for failed_key in (self.key, self.sidecar):
                def lose_response(**kwargs):
                    result = put(**kwargs)
                    if kwargs["Key"] == failed_key and b"new" in kwargs["Body"]:
                        raise TimeoutError()
                    return result

                with patch.object(self.s3, "put_object", side_effect=lose_response), self.assertLogs(handler.log):
                    result = self.request(content="<!-- title: new -->new")
                self.assertEqual(result["statusCode"], 503)
                self.assertEqual(self.objects(), before)

    def test_interruption_between_writes_keeps_recovery_lock(self):
        put = self.s3.put_object

        def interrupt(**kwargs):
            if kwargs["Key"] == self.sidecar:
                raise RuntimeError("interrupted")
            return put(**kwargs)

        with patch.object(self.s3, "put_object", side_effect=interrupt), self.assertRaises(RuntimeError):
            self.request()
        self.assertEqual(set(self.objects()), {self.key, self.lock})
        self.assertEqual(self.request()["statusCode"], 409)

    def test_failed_rollback_preserves_backup_and_blocks_concurrent_replacement(self):
        self.assertEqual(self.request()["statusCode"], 200)
        before = self.objects()
        put = self.s3.put_object

        def fail_metadata(**kwargs):
            if kwargs["Key"] == self.sidecar:
                raise OSError()
            return put(**kwargs)

        with patch.object(self.s3, "put_object", side_effect=fail_metadata), self.assertLogs(handler.log):
            result = self.request(content="changed")
        self.assertEqual(result["statusCode"], 500)
        saved = self.objects()
        previous = json.loads(saved[self.lock])["previous"]
        for key in before:
            self.assertEqual(base64.b64decode(previous[key]["Body"]), before[key])
        self.assertEqual(self.request()["statusCode"], 409)
        self.assertEqual(self.objects(), saved)
