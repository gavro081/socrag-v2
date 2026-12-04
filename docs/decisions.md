# Decisions to make

Questions we've noticed but haven't decided yet, with what we know so far. When one is
decided, move it to "Decided" with the date, the choice and why, and change the code or docs
that depend on it in the same commit.

## Open

### Which model should answer students?

**Why it matters:** answer quality (accuracy, staying within the documents, Macedonian in
Cyrillic and in Latin script) against cost per answer and speed.

**What we know (2026-12-04):**
- Available to our account in eu-north-1: Claude Haiku 4.5 (current default) and Claude Sonnet 4.6,
  both at 10 requests/min. Not available: Haiku 5.5, Sonnet 5, Sonnet 5.5; Sonnet 4.5 is marked legacy.
  Other providers' models on Bedrock (Amazon Nova, Mistral, Llama, ...) haven't been checked.
- Bedrock prices per 1M tokens through the EU inference profile (input / output):
  Haiku 4.5 $1.10 / $5.50, Sonnet 4.6 $3.30 / $16.50. The global profile is 10% cheaper but
  may process requests outside the EU.
- Rough cost per answer (estimate, not measured): ~$0.02 on Haiku, ~$0.06 on Sonnet. Most of it
  is input tokens, mostly the search results sent to the model.
- A small local comparison (12 questions each, same agent code):
  - Sonnet kept the question's script every time (Haiku: 4 of 8 Latin-script questions), made no
    factual errors (Haiku reversed one rule: "at least" instead of "at most"), and found the key
    clause for q17.
  - Sonnet invented contact details once (an email and website not in the documents), and is
    slower (4–10 s against 3–6 s).

**How to decide:**
- Run the test questions (`scripts/agent_local.py --eval all --model <id>`) on each candidate model, several
  runs per question, and score the answers against `expected_answer`.
- Log real token use per answer, so cost comes from measurements, not estimates.
- Look at cost levers that apply to any model before comparing: fewer passages per search,
  prompt caching of the system prompt and tool definition.
- Check what else Bedrock offers in eu-north-1, and whether newer models can be enabled for the account.
- Try a model locally with `scripts/agent_local.py --model <id>`; switching `dev` is one deploy flag: `-c model=<id>`.

## Decided

### One shared environment, no production (2026-12-04)

**Choice:** a single `dev` environment for everyone: one Knowledge Base, agent runtime, API,
site, Cognito pool and domain. Agent and frontend changes are tried locally
(`scripts/agent_local.py`, `scripts/frontend_local.py`); resources only one person needs go in
their sandbox stack (`infra/sandboxes/<name>.py`). There will never be a production environment:
SocRAG is a research project that ends with benchmarks.

**Why:** per-developer copies each needed their own Cognito pool, Google redirect URI and
Cloudflare record (all through Filip), and separate Knowledge Bases would drift apart, so
answers couldn't be compared. The Bedrock quota is shared by the account anyway.
