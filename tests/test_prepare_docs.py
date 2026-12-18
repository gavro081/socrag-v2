import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "rag" / "docs_lambda"))

import prepare_docs  # noqa: E402
from markdown_metadata import HEADER, attributes_for  # noqa: E402


class PrepareDocsTests(unittest.TestCase):
    def test_header_round_trip_and_sanitization(self):
        header = prepare_docs.build_header(
            "lecture-1.md",
            {
                "title": "Алгоритми | Вовед --> дел 1",
                "document_date": "2026-10-01",
                "current_status": "current",
                "assistant_note": "Стари слајдови | провери",
            },
            source_url="https://example.org/lecture-1.pdf",
            last_verified="2026-12-18",
        )
        self.assertEqual(header.count("-->"), 1)
        match = HEADER.match(header + "\n\nBody")
        self.assertIsNotNone(match)
        attrs = attributes_for("lecture-1.md", match.group(1))
        self.assertEqual(attrs["title"], "Алгоритми / Вовед -> дел 1")
        self.assertEqual(attrs["source_url"], "https://example.org/lecture-1.pdf")
        self.assertEqual(attrs["document_date"], "2026-10-01")
        self.assertEqual(attrs["current_status"], "current")
        self.assertEqual(attrs["last_verified"], "2026-12-18")
        self.assertEqual(attrs["assistant_note"], "Стари слајдови / провери")

    def test_invalid_date_and_status_fall_back_safely(self):
        header = prepare_docs.build_header(
            "notes.md",
            {"title": "Notes", "document_date": "October 2026", "current_status": "maybe"},
        )
        match = HEADER.match(header + "\n\nBody")
        attrs = attributes_for("notes.md", match.group(1))
        self.assertNotIn("source_url", attrs)
        self.assertNotIn("document_date", attrs)
        self.assertEqual(attrs["current_status"], "currentness_unresolved")

    def test_prepare_txt_no_llm_and_overwrite_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "Lab Notes 01.txt"
            src.write_text("First paragraph.\n\nSecond paragraph.", encoding="utf-8")
            out_dir = tmp_path / "out"

            target = prepare_docs.prepare_file(src, out_dir=out_dir, use_llm=False)
            self.assertEqual(target.name, "lab-notes-01.md")
            content = target.read_text(encoding="utf-8")
            self.assertIn("First paragraph.", content)
            self.assertIn("current_status: currentness_unresolved", content)

            with self.assertRaises(FileExistsError):
                prepare_docs.prepare_file(src, out_dir=out_dir, use_llm=False)

    def test_rejects_reserved_staff_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "staff-secret.txt"
            src.write_text("Hello world", encoding="utf-8")
            with self.assertRaises(ValueError):
                prepare_docs.prepare_file(src, out_dir=tmp_path / "out", use_llm=False)

    def test_prepare_md_uses_mocked_bedrock_draft(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "rules.md"
            src.write_text("# Член 1\n\nТекст на правилникот.", encoding="utf-8")
            out_dir = tmp_path / "out"
            fake_response = {
                "title": "Тест правилник",
                "document_date": "2025-09-15",
                "current_status": "presumed_current",
                "assistant_note": "",
            }
            with mock.patch.object(
                prepare_docs, "draft_metadata_with_bedrock", return_value=fake_response
            ) as mocked:
                target = prepare_docs.prepare_file(
                    src, out_dir=out_dir, source_url="https://finki.ukim.mk/rules.pdf", use_llm=True
                )
            mocked.assert_called_once()
            match = HEADER.match(target.read_text(encoding="utf-8"))
            attrs = attributes_for(target.name, match.group(1))
            self.assertEqual(
                attrs,
                {
                    "title": "Тест правилник",
                    "source_url": "https://finki.ukim.mk/rules.pdf",
                    "document_date": "2025-09-15",
                    "current_status": "presumed_current",
                    "doc_type": "administrative",
                },
            )

    def test_parse_model_json_strips_fences(self):
        raw = "```json\n" + json.dumps({"title": "Slides", "current_status": "current"}) + "\n```"
        self.assertEqual(prepare_docs._parse_model_json(raw)["title"], "Slides")


if __name__ == "__main__":
    unittest.main()
