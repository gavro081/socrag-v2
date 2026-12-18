#!/usr/bin/env python3
"""Simple, reproducible evaluation for SocRAG v2 against rag/eval/questions.json.

Retrieval only (fast, embeddings only — no chat model quota):
    python scripts/eval_retrieval.py

Retrieval + answers from the deployed dev agent:
    python scripts/eval_retrieval.py --answers --save

Retrieval + answers from local rag/agent/agent.py (e.g. compare models before deploying):
    python scripts/eval_retrieval.py --local-answers --model eu.anthropic.claude-haiku-4-5-20251001-v1:0 --limit 5 --save
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time
import types
import uuid

import boto3

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rag" / "docs_lambda"))
from markdown_metadata import HEADER, attributes_for  # noqa: E402

REGION = "eu-north-1"
QUESTIONS = ROOT / "rag" / "eval" / "questions.json"
DOCUMENTS_DIR = ROOT / "rag" / "documents"
RESULTS_DIR = ROOT / "rag" / "eval" / "results"
DEFAULT_MODEL = "eu.anthropic.claude-haiku-4-5-20251001-v1:0"
TOP_K = 5
ANSWER_PAUSE = 20  # seconds between questions sent to the agent (account quota)


def stack_outputs(stack: str) -> dict:
    cfn = boto3.client("cloudformation", region_name=REGION)
    outputs = cfn.describe_stacks(StackName=stack)["Stacks"][0].get("Outputs", [])
    return {o["OutputKey"]: o["OutputValue"] for o in outputs}


def git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:
        return "unknown"


def document_titles() -> dict[str, str]:
    """Map filename in rag/documents/ -> citation title from its metadata header."""
    titles: dict[str, str] = {}
    for path in DOCUMENTS_DIR.glob("*.md"):
        if path.name == "README.md":
            continue
        text = path.read_text(encoding="utf-8")
        match = HEADER.match(text)
        attrs = attributes_for(path.name, match.group(1) if match else "")
        titles[path.name] = attrs["title"]
    return titles


def document_name(result: dict) -> str:
    uri = result.get("location", {}).get("s3Location", {}).get("uri", "")
    return uri.rsplit("/", 1)[-1]


def summarize_retrieval(rows: list[dict], top_k: int = TOP_K) -> dict:
    by_script: dict[str, dict] = defaultdict(lambda: {"n": 0, "hit1": 0, "hitk": 0, "rr_sum": 0.0})
    by_mode: dict[str, dict] = defaultdict(lambda: {"n": 0, "hit1": 0, "hitk": 0, "rr_sum": 0.0})
    ans_scores: list[float] = []
    unans_scores: list[float] = []
    empty = 0

    for row in rows:
        if row["retrieved_count"] == 0:
            empty += 1
        if not row["answerable"]:
            unans_scores.append(row["top_score"])
            continue
        ans_scores.append(row["top_score"])
        rank = row["rank"]
        for bucket in (by_script[row["script"]], by_mode[row.get("mode", "administrative")]):
            bucket["n"] += 1
            bucket["hit1"] += int(rank == 1)
            bucket["hitk"] += int(rank is not None and rank <= top_k)
            bucket["rr_sum"] += (1.0 / rank) if rank else 0.0

    def _pack(d: dict) -> dict:
        n = d["n"]
        return {
            "n": n,
            "hit1": d["hit1"],
            f"hit{top_k}": d["hitk"],
            "hit1_rate": round(d["hit1"] / n, 3) if n else 0.0,
            f"hit{top_k}_rate": round(d["hitk"] / n, 3) if n else 0.0,
            "mrr": round(d["rr_sum"] / n, 3) if n else 0.0,
        }

    overall = {
        "n": sum(s["n"] for s in by_script.values()),
        "hit1": sum(s["hit1"] for s in by_script.values()),
        "hitk": sum(s["hitk"] for s in by_script.values()),
        "rr_sum": sum(s["rr_sum"] for s in by_script.values()),
    }
    return {
        "overall": _pack(overall),
        "by_script": {script: _pack(s) for script, s in sorted(by_script.items())},
        "by_mode": {mode: _pack(s) for mode, s in sorted(by_mode.items())},
        "empty_retrieval": empty,
        "avg_top_score_answerable": round(statistics.mean(ans_scores), 3) if ans_scores else 0.0,
        "avg_top_score_unanswerable": round(statistics.mean(unans_scores), 3) if unans_scores else 0.0,
    }


def summarize_answers(rows: list[dict]) -> dict:
    latencies = [r["latency_s"] for r in rows if r.get("latency_s") is not None]
    errors = sum(1 for r in rows if r.get("error"))
    answerable = [r for r in rows if r["answerable"] and not r.get("error")]
    citation_hits = sum(1 for r in answerable if r.get("citation_hit"))
    missing_citations = sum(1 for r in answerable if not r.get("sources"))
    unanswerable = [r for r in rows if not r["answerable"] and not r.get("error")]
    unans_no_sources = sum(1 for r in unanswerable if not r.get("sources"))

    return {
        "total": len(rows),
        "errors": errors,
        "answerable_evaluated": len(answerable),
        "citation_hits": citation_hits,
        "citation_hit_rate": round(citation_hits / len(answerable), 3) if answerable else 0.0,
        "missing_citations_on_answerable": missing_citations,
        "unanswerable_evaluated": len(unanswerable),
        "unanswerable_no_sources": unans_no_sources,
        "latency_s_avg": round(statistics.mean(latencies), 2) if latencies else None,
        "latency_s_p50": round(statistics.median(latencies), 2) if latencies else None,
        "latency_s_max": round(max(latencies), 2) if latencies else None,
    }


def eval_retrieval(kb_id: str, questions: list[dict], top_k: int = TOP_K) -> list[dict]:
    client = boto3.client("bedrock-agent-runtime", region_name=REGION)
    rows: list[dict] = []

    print(f"{'id':4} {'mode':6} {'script':8} {'rank':>4} {'top':>6}  question")
    for q in questions:
        q_mode = q.get("mode", "administrative")
        doc_type = "educational" if q_mode == "helper" else "administrative"
        vec_cfg: dict = {
            "numberOfResults": top_k,
            "filter": {"equals": {"key": "doc_type", "value": doc_type}},
        }
        results = client.retrieve(
            knowledgeBaseId=kb_id,
            retrievalQuery={"text": q["question"]},
            retrievalConfiguration={"vectorSearchConfiguration": vec_cfg},
        )["retrievalResults"]
        if not results and q_mode == "administrative":
            results = client.retrieve(
                knowledgeBaseId=kb_id,
                retrievalQuery={"text": q["question"]},
                retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": top_k}},
            )["retrievalResults"]
        names = [document_name(r) for r in results]
        top = round(results[0]["score"], 3) if results else 0.0
        rank = (names.index(q["expected_document"]) + 1) if (q["answerable"] and q["expected_document"] in names) else None
        rows.append({
            "id": q["id"],
            "mode": q_mode,
            "script": q["script"],
            "question": q["question"],
            "answerable": q["answerable"],
            "expected_document": q["expected_document"],
            "expected_title_contains": q.get("expected_title_contains"),
            "expected_section": q.get("expected_section"),
            "expected_answer": q["expected_answer"],
            "rank": rank,
            "top_score": top,
            "retrieved_count": len(results),
            "retrieved_documents": names,
        })
        mode_tag = "helper" if q_mode == "helper" else "admin"
        if not q["answerable"]:
            print(f"{q['id']:4} {mode_tag:6} {q['script']:8} {'n/a':>4} {top:6.3f}  {q['question']}  [unanswerable, top doc: {names[0] if names else '-'}]")
        else:
            print(f"{q['id']:4} {mode_tag:6} {q['script']:8} {rank or '-':>4} {top:6.3f}  {q['question']}")

    summary = summarize_retrieval(rows, top_k=top_k)
    print()
    for script, s in summary["by_script"].items():
        print(f"{script:8}  hit@1 {s['hit1']}/{s['n']}   hit@{top_k} {s[f'hit{top_k}']}/{s['n']}   MRR {s['mrr']:.3f}")
    if len(summary["by_mode"]) > 1:
        for mode_name, s in summary["by_mode"].items():
            print(f"mode:{mode_name:14}  hit@1 {s['hit1']}/{s['n']}   hit@{top_k} {s[f'hit{top_k}']}/{s['n']}   MRR {s['mrr']:.3f}")
    o = summary["overall"]
    print(f"{'overall':8}  hit@1 {o['hit1']}/{o['n']}   hit@{top_k} {o[f'hit{top_k}']}/{o['n']}   MRR {o['mrr']:.3f}")
    print(f"avg top score: answerable {summary['avg_top_score_answerable']:.3f} vs unanswerable {summary['avg_top_score_unanswerable']:.3f}")
    return rows


def _load_local_agent(kb_id: str, model_id: str):
    os.environ.update(KNOWLEDGE_BASE_ID=kb_id, MODEL_ID=model_id, STUB_MODE="false", REGION=REGION)
    sys.path.insert(0, str(ROOT / "rag" / "agent"))
    try:
        import agent  # noqa: PLC0415
    except ModuleNotFoundError as exc:
        sys.exit(f"Missing package ({exc.name}). Run: pip install -r rag/agent/requirements.txt")
    logging.getLogger().setLevel(logging.WARNING)
    logging.getLogger("socrag.agent").setLevel(logging.WARNING)
    return agent


def eval_answers(
    rows: list[dict],
    *,
    mode: str,
    kb_id: str,
    model_id: str,
    pause: float = ANSWER_PAUSE,
) -> None:
    titles = document_titles()
    if mode == "local":
        local_agent = _load_local_agent(kb_id, model_id)
        ask = lambda question, q_mode: local_agent.invoke(
            {"prompt": question, "mode": q_mode}, types.SimpleNamespace(session_id=str(uuid.uuid4()))
        )
    else:
        runtime_arn = stack_outputs("RagAppStack-dev")["AgentRuntimeArn"]
        client = boto3.client("bedrock-agentcore", region_name=REGION)

        def ask(question: str, q_mode: str) -> dict:
            res = client.invoke_agent_runtime(
                agentRuntimeArn=runtime_arn,
                qualifier="DEFAULT",
                runtimeSessionId=str(uuid.uuid4()),
                contentType="application/json",
                accept="application/json",
                payload=json.dumps({"prompt": question, "mode": q_mode}).encode("utf-8"),
            )
            return json.loads(res["response"].read())

    for i, row in enumerate(rows):
        if i and pause > 0:
            time.sleep(pause)
        q_mode = row.get("mode", "administrative")
        start = time.time()
        try:
            reply = ask(row["question"], q_mode)
            latency = round(time.time() - start, 2)
            error = reply.get("error")
            answer = reply.get("answer")
            sources = [s.get("title", "") for s in reply.get("sources", [])]
        except Exception as exc:
            latency = round(time.time() - start, 2)
            error = f"{type(exc).__name__}: {exc}"
            answer = None
            sources = []

        expected_title = titles.get(row["expected_document"] or "")
        expected_substr = row.get("expected_title_contains")
        if row["answerable"]:
            if expected_title:
                citation_hit = expected_title in sources
            elif expected_substr:
                citation_hit = any(expected_substr.lower() in s.lower() for s in sources)
            else:
                citation_hit = False
        else:
            citation_hit = None
        row.update(
            answer=answer,
            sources=sources,
            error=error,
            latency_s=latency,
            citation_hit=citation_hit,
            manual_score=None,  # fill in by hand: 2=correct, 1=partial, 0=wrong (or pass/fail abstention)
        )
        print(f"=== {row['id']} ({q_mode}/{row['script']}) [{latency:.1f} s] {row['question']}")
        print(f"expected: {row['expected_answer']}")
        print(f"answer:   {answer or f'ERROR: {error}'}")
        cite_tag = "" if citation_hit is None else (" [cite OK]" if citation_hit else " [cite MISS]")
        print(f"sources:  {', '.join(sources) or '-'}{cite_tag}\n", flush=True)


def format_markdown_summary(report: dict) -> str:
    cfg = report["config"]
    ret = report["retrieval_summary"]
    o = ret["overall"]
    top_k = cfg["top_k"]
    lines = [
        f"## SocRAG Eval Summary ({cfg['timestamp']})",
        f"- **Mode:** `{cfg['mode']}` · **Model:** `{cfg['model_id']}` · **KB:** `{cfg['knowledge_base_id']}` · **Commit:** `{cfg['git_commit']}` · **Questions:** {cfg['question_count']}",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Retrieval hit@1 (overall) | {o['hit1']}/{o['n']} ({o['hit1_rate']:.1%}) |",
        f"| Retrieval hit@{top_k} (overall) | {o[f'hit{top_k}']}/{o['n']} ({o[f'hit{top_k}_rate']:.1%}) |",
        f"| Retrieval MRR (overall) | {o['mrr']:.3f} |",
        f"| Empty retrievals | {ret['empty_retrieval']} |",
        f"| Avg top score (answerable / unanswerable) | {ret['avg_top_score_answerable']:.3f} / {ret['avg_top_score_unanswerable']:.3f} |",
    ]
    if "answer_summary" in report:
        ans = report["answer_summary"]
        lines += [
            f"| Answer errors / timeouts | {ans['errors']}/{ans['total']} |",
            f"| Citation hit rate (answerable) | {ans['citation_hits']}/{ans['answerable_evaluated']} ({ans['citation_hit_rate']:.1%}) |",
            f"| Unanswerable with 0 cited sources | {ans['unanswerable_no_sources']}/{ans['unanswerable_evaluated']} |",
            f"| Latency avg / p50 / max (s) | {ans['latency_s_avg']} / {ans['latency_s_p50']} / {ans['latency_s_max']} |",
        ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--answers", action="store_true", help="also ask the deployed dev agent each question")
    mode_group.add_argument("--local-answers", action="store_true", help="also ask local rag/agent/agent.py each question")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"model id for --local-answers (default: {DEFAULT_MODEL})")
    parser.add_argument("--mode", choices=["all", "administrative", "helper"], default="all",
                        help="filter questions by assistant mode (default: all)")
    parser.add_argument("--limit", type=int, help="run only the first N questions (smoke test)")
    parser.add_argument("--pause", type=float, default=ANSWER_PAUSE, help=f"seconds between agent calls (default: {ANSWER_PAUSE})")
    parser.add_argument("--top-k", type=int, default=TOP_K, help=f"retrieval top-k (default: {TOP_K})")
    parser.add_argument("--save", nargs="?", const="AUTO", help="save JSON report (default path under rag/eval/results/)")
    args = parser.parse_args()

    questions = json.loads(QUESTIONS.read_text(encoding="utf-8"))["questions"]
    if args.mode != "all":
        questions = [q for q in questions if q.get("mode", "administrative") == args.mode]
    if args.limit:
        questions = questions[:args.limit]

    kb_id = stack_outputs("RagKbStack-dev")["KnowledgeBaseId"]
    rows = eval_retrieval(kb_id, questions, top_k=args.top_k)

    mode = "retrieval_only"
    if args.answers or args.local_answers:
        mode = "local_agent" if args.local_answers else "deployed_agent"
        print()
        eval_answers(rows, mode="local" if args.local_answers else "deployed",
                     kb_id=kb_id, model_id=args.model, pause=args.pause)

    report = {
        "config": {
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "git_commit": git_commit(),
            "knowledge_base_id": kb_id,
            "mode": mode,
            "model_id": args.model if args.local_answers else ("deployed" if args.answers else "none"),
            "top_k": args.top_k,
            "question_count": len(rows),
        },
        "retrieval_summary": summarize_retrieval(rows, top_k=args.top_k),
        "results": rows,
    }
    if args.answers or args.local_answers:
        report["answer_summary"] = summarize_answers(rows)

    print("\n" + format_markdown_summary(report))
    if args.save:
        if args.save == "AUTO":
            RESULTS_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            out_path = RESULTS_DIR / f"{stamp}-{mode}.json"
        else:
            out_path = Path(args.save)
            out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nSaved report to {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
