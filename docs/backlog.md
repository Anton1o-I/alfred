# Project Backlog

Tracked work items not yet scheduled. Newest at top.

---

## Ask Alfred what's on the calendar, and for events and tasks together

**Status:** Not started. Found in real use of the chat page, 2026-12-30.

**What happens today:**
- "What's happening tomorrow?" is understood as `action=query`, but
  `route_after_intent` in `src/alfred/agents/calendar/workflow.py` sends it to
  `mark_unsupported`.
- Listing chores works on its own ("what chores are open?").
- "List my tasks and events" goes to the calendar only, because the
  orchestrator picks one agent per message.

**What to build:**
- A calendar `query` branch: read a date range from the message (tomorrow,
  this week, Friday), fetch with the existing `list_all_family_events`, and
  reply grouped by day. Include searches such as "when is the dentist?".
- A combined "what's going on today?" answer. `routines/morning_briefing.py`
  already gathers both, so reuse it instead of calling two agents.

**Acceptance:**
- "What's on tomorrow?", "what's this week look like?" and "when is the
  dentist?" answer correctly, including when there are no events.
- "What do I have today?" shows events and chores together.
- Scenarios added to `tests/scenarios/`, and `not_yet` removed from the
  calendar agent's `help_info`.

---

## Verify the curator-triage decision-model repos before running either

**Status:** Blocked on manual verification — can't be done from inside a
Claude Code session with no web access.

**Context:** `docs/curator-triage-decision-model.md` names two Hugging
Face repos to test as a replacement for the prompted LLM call in curator
triage: `perplexity-ai/pplx-decider-flash-v1.3` and
`StrandsAgents/strands-decider-E2B-gemma4-v2-2611`. Neither name could be
confirmed to exist or to be controlled by the org it claims during this
session. The export + labelling file (step 1 of the experiment) are done
and don't touch either model; this item blocks step 2 (actually running
them).

**What to check before pulling or running either:**
- The repo exists on HF under the claimed org, and the org is who it
  claims to be (not a same-ish-named squat on a recognizable brand).
- The model card actually describes what the doc claims (typed-question,
  no-training, per-option-probability decision model).
- What code runs on load — the doc itself notes the Perplexity model
  "runs Python code from its repo" (custom modeling code, likely
  `trust_remote_code=True` or equivalent). Read the actual `.py` files
  for network calls, subprocess/exec, writes outside the expected cache
  dir, or anything obfuscated — before first execution, not after.
- Pin an exact revision/commit hash once verified, not a moving tag.
- First run sandboxed: no filesystem/network access beyond the HF
  download and a scratch cache dir — not on a box with live SSH keys,
  `.env`, or the LiteLLM master key reachable.

**Acceptance:** both repos either confirmed safe (existence, ownership,
code reviewed, revision pinned) or rejected/replaced with an alternative,
written up before any `pip install` / `from_pretrained` call against
either happens.

---

## Gmail mobile still trims the daily briefing email

**Status:** Accepted limitation for now. Web Gmail + iOS Mail render
the full email; only Gmail's mobile client shows a "Show trimmed
content" chip that hides the sections + signature.

**What we already removed (didn't fix the mobile trim):**
- `border-top: 1px solid #e5e5ea` on HTML section headers + signature
  container.
- Leading `—` em-dash on the plain-text signature.
- `──────────────────────────────` (30 box-drawing chars) divider lines
  under plain-text section headers.

**What might still be triggering Gmail mobile's heuristic:**
- Plain-text section headers are uppercase + blank-line separated,
  which still resembles signature-block formatting to Gmail's parser.
- The signature line `AI assistant · reply to confirm, correct, or ask
  for changes` reads like a stock email footer.
- Tabular-numerics + repeated row layout in chore/event sections may
  match Gmail's "quoted reply / signature card" pattern detection.

**If we revisit:**
- Try sending HTML-only (drop the plain-text part) and see whether
  Gmail's heuristic still triggers without the secondary signal.
- Try shorter / different signature text — drop "reply to confirm…"
  tagline.
- Consider switching SMTP relay (currently iCloud) since deliverability
  reputation can affect Gmail's mobile rendering choices.
- Worst case: accept it. User sees full email on web Gmail and iOS
  Mail; mobile-Gmail users tap "Show trimmed content" once.

---

## Guardrails so the Anthropic-Sonnet 429 cascade can't recur

**Status:** The original incident is already mitigated — but no test
prevents regression.

**What actually happened (2026-05-17 01:58 UTC / 2026-05-16 18:58 MST):**
Phoenix shows 117 ERROR spans clustered around 01:57:49 UTC, every
one a 500 wrapping a Sonnet `rate_limit_error: 30,000 input tokens
per minute (model: claude-sonnet-4-6)`. **It was not legitimate cloud
traffic hitting the cap** — it was a cascade:

1. Ollama unreachable: `api_base` was set to `${OLLAMA_BASE_URL:=...}`
   (shell-default syntax LiteLLM doesn't expand), so `local-default`
   resolved to a literal URL containing `${...}` and every call 500'd.
2. LiteLLM had `fallbacks: [{local-default: [cloud-default]}, {local-fast:
   [cloud-default]}]` — every failed local call silently retried against
   Anthropic Sonnet.
3. Sonnet's **Tier 1 input-TPM (30k)** blew up first — not RPM, not
   output TPM. Routine traffic was suddenly hammering cloud.
4. LiteLLM router `num_retries: 2` amplified each failure to 3 attempts.

**Already fixed in commit f3ed20d** (Sun 2026-05-17 15:48 PT, 21h after
the incident, as part of an unrelated Qwen 3 upgrade):
- `config/litellm.yaml:57` is now `fallbacks: []` with a comment locking
  in the [No Cloud Fallback] policy.
- `api_base: os.environ/OLLAMA_BASE_URL` (correct LiteLLM env syntax).

**Tier 1 caps for reference:** 50 RPM / 30k input TPM / 8k output TPM.

**Why this is still backlog-worthy:** the config matches policy today,
but nothing stops a future PR from re-adding the fallback or from
silently re-introducing the shell-default URL syntax. Guardrails:

- **Config-shape test.** Parse `config/litellm.yaml` in CI and assert
  `router_settings.fallbacks == []`. Single check, prevents the exact
  regression that caused the incident.
- **Smoke test for env-var expansion.** Boot LiteLLM in CI against
  the committed config with a stub `OLLAMA_BASE_URL` and verify the
  resolved `api_base` doesn't contain `${`. Cheap, catches the other
  half of the cascade.
- **Retry policy review.** With no fallback, `num_retries: 2` against
  a 429-returning upstream is a 3× amplifier. Either drop to 0 (fail
  fast — user sees the error) or add exponential backoff with jitter.
  Probably drop to 0 for cloud; keep 1 retry for local.
- **Pre-flight input-token estimation.** Even with policy correct,
  routine traffic shouldn't be sending ~10k-input-token requests. Add
  a check in `src/alfred/budget/` that warns/errors when a single call
  exceeds, say, 5k input tokens — that's an in-prompt issue, not a
  rate-limit one.
- **Phoenix alert / log signal.** Currently 429s show up as buried
  ERROR spans. Add a structured log line (`event_type=rate_limited`
  with provider + model + retry-after) so future incidents are
  greppable.

**Out of scope for now:**
- Multi-key load balancing, tier upgrade, queueing layer — premature
  until we're actually exercising the cap with real cloud traffic.
- Automatic cloud→local fallback — explicitly against policy.

**Acceptance:**
- CI fails if `fallbacks` is re-added or if the LiteLLM config can't
  resolve env vars cleanly.
- Cloud retries on 429 drop to 0 (or backoff-with-cap) — config diff
  + one trace shown.
- A test prompt > 5k input tokens trips the new budget warning.
