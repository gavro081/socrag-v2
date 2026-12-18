"""The SocRAG agent, served by AgentCore Runtime (POST /invocations, GET /ping on port 8080).

Request:  {"prompt": "How many times can I retake an exam?"}
Chat Lambda also supplies turn_id and recent completed history for recovery.
Response: {"answer": "...", "sources": [{"title", "source_url", "score", "excerpt"}]}

Environment:
    KNOWLEDGE_BASE_ID  Knowledge Base to search
    MODEL_ID           Bedrock model or inference profile id
    STUB_MODE          "true" -> echo the question without calling any model
    REGION             AWS region (default eu-north-1)

Run locally against the real Knowledge Base:
    KNOWLEDGE_BASE_ID=... MODEL_ID=... STUB_MODE=false python agent.py
    curl -s localhost:8080/invocations -H 'content-type: application/json' -d '{"prompt": "..."}'
"""

import logging
import os
import re
import threading

import boto3
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from strands import Agent, tool
from strands.models import BedrockModel

REGION = os.environ.get("REGION", "eu-north-1")
KNOWLEDGE_BASE_ID = os.environ.get("KNOWLEDGE_BASE_ID", "")
MODEL_ID = os.environ.get("MODEL_ID", "eu.anthropic.claude-haiku-4-5-20251001-v1:0")
STUB_MODE = os.environ.get("STUB_MODE", "false").lower() == "true"
RESULTS_PER_SEARCH = 5
VALID_MODES = {"administrative", "helper"}

HELPER_SYSTEM_PROMPT = """\
You are a FINKI study helper that explains concepts and helps students learn from course \
materials (lecture slides, labs, and study notes).

Rules:
- Use earlier messages to understand references in follow-ups. Verify facts and cite \
documents using the search results for the current question, even when you answered it before.
- Call search_faculty_documents before answering. Search in the language of the course \
materials (Macedonian Cyrillic or English); if the question is in Latin-script Macedonian, \
also search in Macedonian Cyrillic or key English technical terms from the slides.
- Answer strictly from the retrieved course materials. Explain clearly, break down steps, \
and give concrete examples or hints based on the slides. If the retrieved materials do not \
cover the topic, say plainly that you could not find it in the uploaded course slides/materials \
and do not invent definitions or formulas.
- Name the document/presentation and, when visible, the slide or page number.
- Reply in the language and script of the question: Cyrillic Macedonian -> Cyrillic; \
Latin-script Macedonian -> Macedonian in Latin letters; English -> English.
- In a Cyrillic reply, write Macedonian words in Cyrillic (standard English technical terms \
and code identifiers from the slides may stay in English).
- End your reply with one last line listing the search results you used, by their [S...] \
labels, for example "SOURCES: S1, S3". Write "SOURCES: none" if you used none. Always write \
the word SOURCES in English capitals, whatever the language of the reply. This line is \
removed before the student sees the answer. Do not mention the [S...] labels anywhere else.
"""

SYSTEM_PROMPT = """\
You answer questions about FINKI (Faculty of Computer Science and Engineering, \
Ss. Cyril and Methodius University in Skopje) from the faculty's official documents: study \
and exam rules, grading, procedures, partnerships with companies, and anything else they cover.

Rules:
- Use earlier messages to understand references in follow-ups. Verify facts and cite \
documents using the search results for the current question, even when you answered it before.
- Call search_faculty_documents before answering any question about the faculty. Never say \
a question is outside what you can answer without searching first. The documents are in \
Macedonian Cyrillic, so write search queries in Macedonian Cyrillic. If the question is in \
Latin-script Macedonian (for example "kolku pati mozam da polagam ispit"), convert it to \
Cyrillic for the search. Official laws and rulebooks often use the full name „Факултет за \
информатички науки и компјутерско инженерство“ instead of the acronym „ФИНКИ“, so if a \
search using „ФИНКИ“ does not find the answer, search again using the full name or broader \
topic keywords. You may search more than once with different wording.
- Answer only from the search results. If they do not contain the answer, say that you could \
not find it in the faculty documents and suggest asking the Student Office \
(Студентска служба). Never guess a rule, number or deadline.
- If the results cover the question only in part, say what they do say, and say plainly what \
they do not say. Do not draw conclusions the text does not state, and do not open with a yes \
or no that the text does not state directly.
- Name the document and, when there is one, the article (Член) each rule comes from.
- If a search result has a NOTE, tell the student what it says, because it means the rule \
may be out of date.
- Reply in the language and script of the question, even though the documents are in \
Cyrillic: Cyrillic Macedonian -> Cyrillic; Latin-script Macedonian -> Macedonian in Latin \
letters (for example "Mozhesh da go polagash ispitot najmnogu chetiri pati"); English -> English.
- In a Cyrillic reply, write every Macedonian word fully in Cyrillic letters, never mixing in \
Latin letters.
- Keep answers short and direct.
- End your reply with one last line listing the search results you used, by their [S...] \
labels, for example "SOURCES: S1, S3". Write "SOURCES: none" if you used none. Always write \
the word SOURCES in English capitals, whatever the language of the reply. This line is \
removed before the student sees the answer. Do not mention the [S...] labels anywhere else.
"""

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("socrag.agent")

CYRILLIC = re.compile(r"[Ѐ-ӿ]")
LATIN = re.compile(r"[A-Za-z]")
QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'|„[^“”\"]*[“”\"]|«[^»]*»")
# The SOURCES line, wherever it is, with or without markdown around it; also a list form
# ("SOURCES:" followed by "- S2" lines). Uppercase only, so words like "resources:" in the
# answer are left alone.
SOURCES_LINE = re.compile(
    r"^[ \t>*_]*SOURCES[*_ \t]*:[*_ \t]*(?P<labels>[^\n]*)(?P<list>(?:\n[ \t]*[-*][ \t]*\[?S\d+\]?[ \t]*)*)",
    re.MULTILINE)
INLINE_LABEL = re.compile(r"[ \t]*\[S\d+(?:,\s*S\d+)*\]")


def _is_latin(prompt: str) -> bool:
    """True if the question is mostly in Latin letters (quoted text, such as a document
    title in Cyrillic, does not count)."""
    text = QUOTED.sub(" ", prompt)
    return len(LATIN.findall(text)) > len(CYRILLIC.findall(text))


def _script_reminder(prompt: str) -> str:
    """A per-question reminder of the reply script: the model tends to answer in Cyrillic
    after reading Cyrillic documents, whatever the system prompt says."""
    if not _is_latin(prompt):
        return prompt
    return (f"{prompt}\n\n(Reply in Latin letters, in the language of this question: "
            "if it is English or a short ambiguous word like 'test' or 'hi', reply in English. "
            "Only reply in Macedonian in Latin letters if the question is clearly written in Macedonian.)")


# Macedonian Cyrillic -> Latin, as students write it (ж -> zh, ќ -> kj, ...).
CYR_TO_LAT = dict(zip("абвгдеизклмнопрстуфхцјѐѝ", "abvgdeizklmnoprstufhcjei")) | {
    "ѓ": "gj", "ж": "zh", "ѕ": "dz", "љ": "lj", "њ": "nj", "ќ": "kj", "ч": "ch", "џ": "dzh",
    "ш": "sh"}


def _to_latin(text: str) -> str:
    """Write any Cyrillic letters in Latin. A capital digraph letter stays all capitals
    next to other capitals (ЏЕБ -> DZHEB) and is capitalised otherwise (Џеб -> Dzheb)."""
    out = []
    for i, ch in enumerate(text):
        latin = CYR_TO_LAT.get(ch.lower())
        if latin is None:
            out.append(ch)
        elif not ch.isupper():
            out.append(latin)
        else:
            near = text[i - 1:i] + text[i + 1:i + 2]
            out.append(latin.upper() if any(c.isupper() for c in near) else latin.capitalize())
    return "".join(out)


def _fix_script(answer: str) -> str:
    """In a Latin-script answer the model sometimes slips into Cyrillic mid-word
    ("poднесува"); write those letters in Latin. Whether the answer is Latin is judged
    from the answer itself, so a Cyrillic answer to a short Latin-looking follow-up
    ("ECTS?") is never converted as a whole. Cyrillic answers are left as they are:
    a stray Latin letter there may stand for a look-alike (p for р) or a transliteration
    (p for п), which can't be told apart reliably, so such words are only logged."""
    if _is_latin(answer):
        return _to_latin(answer)
    mixed = [w for w in re.findall(r"[^\W\d_]+", answer) if CYRILLIC.search(w) and LATIN.search(w)]
    if mixed:
        log.warning("mixed-script words in answer: %s", mixed)
    return answer


def _split_sources(answer: str, found: list[dict]) -> tuple[str, list[dict]]:
    """Strip source labels and resolve them only against this question's results."""
    matches = list(SOURCES_LINE.finditer(answer))
    answer_clean = INLINE_LABEL.sub("", SOURCES_LINE.sub("", answer))
    answer_clean = re.sub(r"\n{3,}", "\n\n", answer_clean).strip()
    if not matches:
        return answer_clean, found
    last = matches[-1]
    listed = last.group("labels") + last.group("list")
    if re.fullmatch(r"[\s*_]*none[\s.*_]*", last.group("labels"), re.IGNORECASE) and not last.group("list"):
        return answer_clean, []
    labels = set(re.findall(r"\bS?(\d+)\b", listed))
    used = [s for s in found if s["label"] in labels]
    return answer_clean, used or found


app = BedrockAgentCoreApp()
kb_client = boto3.client("bedrock-agent-runtime", region_name=REGION)


class _Session:
    """Serialize questions even when replacing an out-of-sync Strands agent."""

    def __init__(self):
        self.lock = threading.Lock()
        self.current: tuple[Agent, dict] | None = None
        self.last_turn: str | None = None
        self.mode: str = "administrative"


_sessions: dict[str, _Session] = {}
_sessions_lock = threading.Lock()


def _format_results(results: list[dict], state: dict) -> str:
    if not results:
        return "No matching passages found."
    blocks = []
    for result in results:
        metadata = result.get("metadata", {})
        title = metadata.get("title", "unknown document")
        source_url = metadata.get("source_url", "")
        text = result["content"]["text"]
        score = round(result.get("score", 0.0), 3)
        # One label per document, kept for the whole session.
        with state["labels_lock"]:
            source = next((s for s in state["sources"] if s["title"] == title), None)
            if source is None:
                source = {"label": str(len(state["sources"]) + 1), "title": title}
                state["sources"].append(source)
            if source["label"] not in state["turn"]:
                source.update(source_url=source_url, score=score, excerpt=text[:300])
            state["turn"].add(source["label"])
        header = f"[S{source['label']}] {title} (relevance {score})"
        note = metadata.get("assistant_note")
        if note:
            header += f"\nNOTE: {note}"
        blocks.append(f"{header}\n{text}")
    return "\n\n---\n\n".join(blocks)


def _new_agent(history: list[dict], mode: str = "administrative") -> tuple[Agent, dict]:
    state: dict = {"sources": [], "turn": set(), "labels_lock": threading.Lock()}
    is_helper = mode == "helper"

    @tool
    def search_faculty_documents(query: str) -> str:
        """Search FINKI's documents. In administrative mode searches official rules, grading,
        procedures and fees; in helper mode searches course lecture slides and study materials.
        Returns the most relevant passages, each with an [S...] label and its document title.

        Args:
            query: What to look for (Macedonian Cyrillic, or English technical terms for slides).
        """
        vec_cfg: dict = {"numberOfResults": RESULTS_PER_SEARCH}
        if is_helper:
            vec_cfg["filter"] = {"equals": {"key": "doc_type", "value": "educational"}}
            response = kb_client.retrieve(
                knowledgeBaseId=KNOWLEDGE_BASE_ID,
                retrievalQuery={"text": query},
                retrievalConfiguration={"vectorSearchConfiguration": vec_cfg},
            )
        else:
            vec_cfg["filter"] = {"equals": {"key": "doc_type", "value": "administrative"}}
            response = kb_client.retrieve(
                knowledgeBaseId=KNOWLEDGE_BASE_ID,
                retrievalQuery={"text": query},
                retrievalConfiguration={"vectorSearchConfiguration": vec_cfg},
            )
            if not response.get("retrievalResults"):
                # Backwards-compatible fallback when older KB docs do not carry doc_type yet.
                response = kb_client.retrieve(
                    knowledgeBaseId=KNOWLEDGE_BASE_ID,
                    retrievalQuery={"text": query},
                    retrievalConfiguration={"vectorSearchConfiguration": {"numberOfResults": RESULTS_PER_SEARCH}},
                )
        log.info("search (%s) %r -> %d results", mode, query, len(response["retrievalResults"]))
        return _format_results(response["retrievalResults"], state)

    # History is plain dialogue. Never replay tool calls, source labels or
    # additional system instructions from stored messages.
    messages = []
    for turn in history:
        messages.append({"role": "user", "content": [{"text": turn["question"]}]})
        messages.append({"role": "assistant", "content": [{"text": turn["answer"]}]})
    agent = Agent(
        model=BedrockModel(model_id=MODEL_ID, region_name=REGION, temperature=0.2),
        system_prompt=HELPER_SYSTEM_PROMPT if is_helper else SYSTEM_PROMPT,
        messages=messages,
        tools=[search_faculty_documents],
        callback_handler=None,
    )
    return agent, state


@app.entrypoint
def invoke(payload: dict, context) -> dict:
    prompt = (payload.get("prompt") or "").strip()
    if not prompt:
        return {"error": "Empty prompt."}

    if STUB_MODE:
        return {"answer": f"[stub mode, no model called] You asked: {prompt}", "sources": []}

    session_id = getattr(context, "session_id", None) or "local"
    history = payload.get("history", [])
    turn_id = payload.get("turn_id")
    mode = payload.get("mode") if payload.get("mode") in VALID_MODES else "administrative"
    previous = history[-1]["turn_id"] if history else None
    with _sessions_lock:
        if session_id not in _sessions:
            _sessions[session_id] = _Session()
        session = _sessions[session_id]

    with session.lock:
        # A timed-out invocation may have advanced Strands without committing
        # the turn in DynamoDB. Rebuild only when the two histories diverge or mode changes.
        if session.current is None or session.mode != mode or (turn_id and session.last_turn != previous):
            session.current = _new_agent(history, mode=mode)
            session.mode = mode
        agent, state = session.current
        state["turn"] = set()
        try:
            result = agent(_script_reminder(prompt))
        except Exception as exc:  # surface model/permission errors to the caller in this PoC
            session.current = None
            log.exception("agent failed")
            return {"error": f"{type(exc).__name__}: {exc}"}
        session.last_turn = turn_id
        found = [s.copy() for s in state["sources"] if s["label"] in state["turn"]]
        answer, used = _split_sources(str(result).strip(), found)
    answer = _fix_script(answer)
    return {"answer": answer,
            "sources": [{k: v for k, v in s.items() if k != "label"} for s in used]}


if __name__ == "__main__":
    app.run()
