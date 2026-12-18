import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import eval_retrieval  # noqa: E402


class EvalRetrievalTests(unittest.TestCase):
    def test_summarize_retrieval_mrr_and_hits(self):
        rows = [
            {"script": "cyrillic", "answerable": True, "rank": 1, "top_score": 0.80, "retrieved_count": 5},
            {"script": "cyrillic", "answerable": True, "rank": 2, "top_score": 0.70, "retrieved_count": 5},
            {"script": "latin", "answerable": True, "rank": None, "top_score": 0.60, "retrieved_count": 5},
            {"script": "latin", "answerable": False, "rank": None, "top_score": 0.40, "retrieved_count": 0},
        ]
        summary = eval_retrieval.summarize_retrieval(rows, top_k=5)
        self.assertEqual(summary["overall"]["hit1"], 1)
        self.assertEqual(summary["overall"]["hit5"], 2)
        self.assertEqual(summary["overall"]["mrr"], 0.5)  # (1 + 0.5 + 0) / 3
        self.assertEqual(summary["by_script"]["cyrillic"]["mrr"], 0.75)
        self.assertEqual(summary["empty_retrieval"], 1)
        self.assertEqual(summary["avg_top_score_answerable"], 0.7)
        self.assertEqual(summary["avg_top_score_unanswerable"], 0.4)

    def test_summarize_answers_separates_errors_and_citations(self):
        rows = [
            {"answerable": True, "latency_s": 3.0, "error": None, "sources": ["Doc A"], "citation_hit": True},
            {"answerable": True, "latency_s": 5.0, "error": None, "sources": [], "citation_hit": False},
            {"answerable": True, "latency_s": 1.0, "error": "TimeoutError", "sources": [], "citation_hit": False},
            {"answerable": False, "latency_s": 4.0, "error": None, "sources": [], "citation_hit": None},
        ]
        summary = eval_retrieval.summarize_answers(rows)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["answerable_evaluated"], 2)
        self.assertEqual(summary["citation_hits"], 1)
        self.assertEqual(summary["citation_hit_rate"], 0.5)
        self.assertEqual(summary["missing_citations_on_answerable"], 1)
        self.assertEqual(summary["unanswerable_no_sources"], 1)
        self.assertEqual(summary["latency_s_max"], 5.0)


if __name__ == "__main__":
    unittest.main()
