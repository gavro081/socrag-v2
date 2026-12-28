import base64
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import boto3
from moto import mock_aws

from scripts import kb_upload
from rag.docs_lambda import document_processor as processor, handler
from rag.docs_lambda.zip_extractor import extract_documents


def archive(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, content in entries.items():
            bundle.writestr(name, content)
    return buf.getvalue()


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

                with patch.object(self.s3, "put_object", side_effect=lose_response), self.assertLogs(processor.log):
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

        with patch.object(self.s3, "put_object", side_effect=fail_metadata), self.assertLogs(processor.log):
            result = self.request(content="changed")
        self.assertEqual(result["statusCode"], 500)
        saved = self.objects()
        previous = json.loads(saved[self.lock])["previous"]
        for key in before:
            self.assertEqual(base64.b64decode(previous[key]["Body"]), before[key])
        self.assertEqual(self.request()["statusCode"], 409)
        self.assertEqual(self.objects(), saved)

    def test_mixed_zip_shares_type_without_starting_sync(self):
        slides = archive({"ppt/slides/slide1.xml": "<p><t>Normalization</t></p>"})
        raw = archive({
            "lectures/joins.pptx": slides,
            "notes.md": "<!-- title: Notes | doc_type: administrative -->\nSQL",
            "practice.txt": "Exercises",
            "__MACOSX/._practice.txt": "ignored",
        })
        with patch.object(handler, "_start_sync") as sync:
            results = [processor.process_document(name, content, doc_type="educational")
                       for name, content in extract_documents(raw)]
            sync.assert_not_called()
        self.assertEqual([r["filename"] for r in results], ["joins.md", "notes.md", "practice.md"])
        saved = self.objects()
        self.assertEqual(saved["originals/staff-joins.pptx"], slides)
        self.assertEqual(saved["documents/staff-notes.md"], b"SQL")
        for result in results:
            key = "documents/staff-" + result["filename"] + ".metadata.json"
            self.assertEqual(json.loads(saved[key])["metadataAttributes"]["doc_type"], "educational")

    def test_invalid_archives_are_rejected_before_publishing(self):
        for raw in (b"broken", archive({}), archive({"../unsafe.md": "x"}),
                    archive({"nested.zip": "x"}), archive({"a.pdf": "x", "dir/a.pptx": "y"}),
                    archive({f"{i}.md": "x" for i in range(4)}),
                    archive({"huge.md": b"x" * (processor.MAX_BYTES + 1)})):
            with self.assertRaises(processor.DocumentError):
                extract_documents(raw)
        self.assertEqual(self.objects(), {})

    def test_original_write_failure_restores_all_objects_and_skips_sync(self):
        def upload(text):
            slides = archive({"ppt/slides/slide1.xml": f"<p><t>{text}</t></p>"})
            return self.request(filename="slides.pptx", title=text,
                                content_base64=base64.b64encode(slides).decode())

        self.assertEqual(upload("old")["statusCode"], 200)
        previous = self.objects()
        put = self.s3.put_object

        def lose_response(**kwargs):
            result = put(**kwargs)
            key = kwargs["Key"]
            if key.startswith("originals/") and kwargs["Body"] != previous[key]:
                raise TimeoutError()
            return result

        with patch.object(self.s3, "put_object", side_effect=lose_response), \
                patch.object(handler, "_start_sync") as sync, self.assertLogs(processor.log):
            self.assertEqual(upload("new")["statusCode"], 503)
            sync.assert_not_called()
        self.assertEqual(self.objects(), previous)

    def test_pptx_upload_auto_metadata_and_sync(self):

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                "<p:cSld><p:spTree><p:sp><p:txBody>"
                "<a:p><a:r><a:t>Алгоритми и податочни структури</a:t></a:r></a:p>"
                "<a:p><a:r><a:t>Предавање 1</a:t></a:r></a:p>"
                "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
            )
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        drafted = {"title": "Алгоритми — Предавање 1", "document_date": "2026-10-01", "current_status": "current"}
        with patch.object(processor, "_draft_metadata", return_value=drafted) as mock_draft, \
             patch.object(handler, "_start_sync", return_value={"sync": "started", "ingestion_job_id": "job-1"}):
            res = self.request(
                filename="lecture1.pptx", content=None, content_base64=b64,
                authority_url="https://courses.finki.ukim.mk/lecture1.pptx", auto_metadata=True,
            )
        self.assertEqual(res["statusCode"], 200, res)
        self.assertEqual(json.loads(res["body"]), {"filename": "lecture1.md", "sync": "started", "ingestion_job_id": "job-1"})
        mock_draft.assert_called_once()
        saved = self.objects()
        self.assertIn("Алгоритми и податочни структури", saved["documents/staff-lecture1.md"].decode())
        attrs = json.loads(saved["documents/staff-lecture1.md.metadata.json"])["metadataAttributes"]
        self.assertEqual(attrs["title"], "Алгоритми — Предавање 1")
        self.assertEqual(attrs["source_url"], "https://courses.finki.ukim.mk/lecture1.pptx")
        self.assertEqual(attrs["document_date"], "2026-10-01")

    def test_txt_and_pdf_validation(self):
        res = self.request(filename="notes.txt", content="Plain text notes", title="Custom Title", doc_type="educational")
        self.assertEqual(res["statusCode"], 200)
        saved = self.objects()
        self.assertEqual(saved["documents/staff-notes.md"].decode(), "Plain text notes")
        attrs = json.loads(saved["documents/staff-notes.md.metadata.json"])["metadataAttributes"]
        self.assertEqual(attrs["title"], "Custom Title")
        self.assertEqual(attrs["doc_type"], "educational")

        # Invalid URL and invalid doc_type rejected.
        self.assertEqual(self.request(filename="notes.txt", content="hi", authority_url="http://insecure.org")["statusCode"], 400)
        self.assertEqual(self.request(filename="notes.txt", content="hi", doc_type="invalid")["statusCode"], 400)
        # Oversized binary rejected.
        big = base64.b64encode(b"x" * (processor.MAX_BINARY_BYTES + 1)).decode("ascii")
        self.assertEqual(self.request(filename="huge.pdf", content=None, content_base64=big)["statusCode"], 413)

    def test_presigned_download_for_uploaded_pptx(self):
        import io
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "ppt/slides/slide1.xml",
                '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
                'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
                '<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>Post-cloud</a:t></a:r></a:p>'
                '</p:txBody></p:sp></p:spTree></p:cSld></p:sld>',
            )
        raw = buf.getvalue()
        up = self.request(
            filename="slides.pptx",
            content=None,
            content_base64=base64.b64encode(raw).decode("ascii"),
            doc_type="educational",
        )
        self.assertEqual(up["statusCode"], 200)
        saved = self.objects()
        self.assertEqual(saved["originals/staff-slides.pptx"], raw)
        meta = json.loads(saved["documents/staff-slides.md.metadata.json"])["metadataAttributes"]
        self.assertEqual(meta["source_url"], "/api/docs/download?file=staff-slides.pptx")

        # Any signed-in student (no staff group) can fetch a presigned download URL.
        dl = handler.handler({
            "routeKey": "GET /api/docs/download",
            "queryStringParameters": {"file": "staff-slides.pptx"},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "student-1"}}}},
        }, None)
        self.assertEqual(dl["statusCode"], 200)
        self.assertIn("originals/staff-slides.pptx", json.loads(dl["body"])["url"])

        # Unauthenticated, path traversal, and missing file are rejected.
        unauth = handler.handler(
            {"routeKey": "GET /api/docs/download", "queryStringParameters": {"file": "staff-slides.pptx"}}, None
        )
        self.assertEqual(unauth["statusCode"], 401)
        bad = handler.handler({
            "routeKey": "GET /api/docs/download",
            "queryStringParameters": {"file": "../secret.pdf"},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "student-1"}}}},
        }, None)
        self.assertEqual(bad["statusCode"], 400)
        missing = handler.handler({
            "routeKey": "GET /api/docs/download",
            "queryStringParameters": {"file": "staff-missing.pdf"},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "student-1"}}}},
        }, None)
        self.assertEqual(missing["statusCode"], 404)

    def test_sync_status_polling(self):
        # Non-staff cannot poll sync status.
        forbid = handler.handler({
            "routeKey": "GET /api/docs/sync-status",
            "queryStringParameters": {"job_id": "job-1"},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "student-1"}}}},
        }, None)
        self.assertEqual(forbid["statusCode"], 403)

        # Invalid job_id rejected.
        bad = handler.handler({
            "routeKey": "GET /api/docs/sync-status",
            "queryStringParameters": {"job_id": "../bad"},
            "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "staff-1", "cognito:groups": ["staff"]}}}},
        }, None)
        self.assertEqual(bad["statusCode"], 400)

        # Valid staff request returns Bedrock job status.
        fake_client = Mock()
        fake_client.get_ingestion_job.return_value = {
            "ingestionJob": {"status": "COMPLETE", "statistics": {"numberOfNewDocumentsIndexed": 1}}
        }
        with patch.dict(os.environ, {"KNOWLEDGE_BASE_ID": "KB1", "DATA_SOURCE_ID": "DS1"}), \
             patch.object(handler.boto3, "client", return_value=fake_client):
            ok = handler.handler({
                "routeKey": "GET /api/docs/sync-status",
                "queryStringParameters": {"job_id": "job-1"},
                "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "staff-1", "cognito:groups": ["staff"]}}}},
            }, None)
        self.assertEqual(ok["statusCode"], 200)
        body = json.loads(ok["body"])
        self.assertEqual(body["status"], "COMPLETE")
        self.assertEqual(body["statistics"]["numberOfNewDocumentsIndexed"], 1)
