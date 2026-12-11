import base64
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, unquote, urlsplit

import boto3
from botocore.config import Config

from scripts import kb_upload
from rag.docs_lambda import handler


class StaffUploads(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(kb_upload, "DOCUMENTS_DIR", self.root))
        self.enterContext(patch.object(sys, "argv", ["kb_upload.py", "--no-sync"]))
        self.outputs = self.enterContext(patch.object(kb_upload, "stack_outputs", return_value={"DocumentsBucketName": "test"}))
        self.s3 = boto3.client("s3", region_name="eu-north-1", aws_access_key_id="test", aws_secret_access_key="test",
                               config=Config(signature_version="s3v4"))
        self.put = self.enterContext(patch.object(self.s3, "put_object"))
        self.enterContext(patch.object(boto3, "client", return_value=self.s3))
        self.enterContext(patch.dict(os.environ, DOCUMENTS_BUCKET="test", AWS_REGION="eu-north-1"))

    def test_cleanup_ownership(self):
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

    def request(self, groups, **overrides):
        data = {"filename": "правилник.md", "header": "", "checksum": base64.b64encode(hashlib.sha256(b"body").digest()).decode()}
        claims = {"sub": "user", "cognito:groups": groups}
        return handler.handler({"requestContext": {"authorizer": {"jwt": {"claims": claims}}},
                                "body": json.dumps(data | overrides)}, None)

    def test_authorization_and_invalid_requests(self):
        self.assertEqual(handler.handler({}, None)["statusCode"], 401)
        self.assertEqual(self.request("[student ex-staff]")["statusCode"], 403)
        for fields in ({"filename": "../doc.md"}, {"filename": "x.pdf"}, {"checksum": "invalid"}):
            self.assertEqual(self.request(["staff"], **fields)["statusCode"], 400)
        self.put.assert_not_called()

    def test_citation_and_signed_retry(self):
        header = "title: Правилник за докторски студии | authority_url: https://example.org/doc.pdf | document_date: unresolved | current_status: historical"
        source = self.root / "правилник.md"
        source.write_text(f"<!-- {header} -->\nТекст", encoding="utf-8")
        args = []
        for _ in range(2):
            res = self.request("[faculty staff]", header=header)
            self.assertEqual(res["statusCode"], 200)
            result = json.loads(res["body"])
            query = parse_qs(urlsplit(result["url"]).query)
            self.assertEqual(query["X-Amz-Expires"], ["300"])
            self.assertIn("x-amz-checksum-sha256", query["X-Amz-SignedHeaders"][0].split(";"))
            args.append(self.put.call_args.kwargs)
        self.assertEqual(args[0], args[1])
        self.assertEqual(args[0]["Key"], "documents/staff-правилник.md.metadata.json")
        metadata = json.loads(args[0]["Body"])["metadataAttributes"]
        self.assertEqual(metadata, kb_upload.prepare(source)[1])
        self.assertEqual(metadata, {"title": "Правилник за докторски студии", "source_url": "https://example.org/doc.pdf", "current_status": "historical"})
        self.request("staff")
        self.assertEqual(json.loads(self.put.call_args.kwargs["Body"])["metadataAttributes"], {"title": "правилник"})

    def test_corrected_file_reuses_key_and_signs_new_checksum(self):
        for body, title in [(b"first edition", "Original"), (b"second edition", "Corrected")]:
            checksum = base64.b64encode(hashlib.sha256(body).digest()).decode()
            result = self.request("staff", header=f"title: {title}", checksum=checksum)
            self.assertEqual(result["statusCode"], 200)
            upload = json.loads(result["body"])
            url = urlsplit(upload["url"])
            self.assertEqual(unquote(url.path), "/documents/staff-правилник.md")
            self.assertIn("x-amz-checksum-sha256", parse_qs(url.query)["X-Amz-SignedHeaders"][0].split(";"))
            self.assertEqual(upload["headers"]["x-amz-checksum-sha256"], checksum)
            sidecar = self.put.call_args.kwargs
            self.assertEqual(sidecar["Key"], "documents/staff-правилник.md.metadata.json")
            self.assertEqual(json.loads(sidecar["Body"])["metadataAttributes"]["title"], title)
