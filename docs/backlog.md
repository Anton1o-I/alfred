# Project Backlog

Tracked work items not yet scheduled. Newest at top.

---

## Spend page in Alfred chat

**Status:** Not started. Proposed 2026-12-31, not yet approved.

A read-only page showing this month's spend against the limit, by app and by
model. It uses the Tailscale login chat already checks, so there is no password.
The LiteLLM dashboard has its own admin login and is only needed to change keys
or the limit.

- Data: `app.gateway_spend.this_month()` in `src/scaffold/budget/gateway.py`.
- Decide whether everyone on the chat allowlist sees it, or only the primary user.
- Point an "AI Spend" Homepage tile at the page. The gateway port then doesn't
  need to be on the tailnet.

---

## Finish the spend tracking rollout

**Status:** Gateway is live with the new config. The code in `home-agent`,
`llm-gateway` and `codegen-mcp` is written but not committed (2026-12-31).

- [ ] Commit and push the three repos, once approved.
- [ ] `sudo systemctl restart alfred-chat alfred-server alfred-scheduler`. Until
      then Alfred uses the master key, which skips the monthly limit, and no
      spend alerts run.
- [ ] Restart Claude Code so `codegen-mcp` picks up its own key.
- [ ] Remove the unused `LITELLM_MASTER_KEY` from Alfred's `.env`.

---

## Calendar create mistakes the scenarios keep catching

**Status:** Not started. The first two fail on nearly every run, and did before
the calendar question work on 2026-12-31.

- `this_friday`: "this Friday" is booked on Thursday.
- `explicit_calendar_date_with_duration`: the event is titled "Add a doctor
  appointment" instead of "Doctor appointment".
- `relative_next_one_exclusion`: "Monday, not tomorrow, the next one" books
  tomorrow. Requests like this went to the paid model until calendar became
  local-only. The local model failed it 5 times out of 5.

`named_periods` in `src/alfred/agents/calendar/query.py` works dates out in
code for questions. The create prompt could use the same approach.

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
