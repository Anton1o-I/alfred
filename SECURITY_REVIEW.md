# Alfred — Security Review

**Scope:** Read-only audit of the Alfred multi-agent home assistant codebase at `/home/ant/dev/home-agent` as of 2026-05-18 (HEAD `eb752da`). Repo is public on GitHub.

**Auditor persona:** senior offensive-security / AppSec engineer. Threat-model first.

---

## Executive summary

- **No real secrets are committed.** `.gitignore` covers `.env`, Google OAuth files, `*.db`, `*.key`/`*.pem`; tracked `.env.example` has only placeholder values. Git history is one initial commit + clean follow-ups; no historical credential leaks. (Caveat: must trust that the local `.env` was never `git add`-ed manually — verified clean now.)
- **The infrastructure layer is the soft underbelly.** Every Docker service in `docker-compose.yml` binds to `0.0.0.0` with no auth or LAN-only restriction: Ollama (`:11434`), Phoenix UI with full prompt/response history (`:6006`), n8n workflow editor (`:5678`, basic auth env vars not set, `N8N_SECURE_COOKIE=false`), LiteLLM proxy (`:4000`). Anyone on the LAN — including a compromised IoT device — can read traces, drive Ollama, edit n8n workflows (RCE-equivalent), or burn the Anthropic key through LiteLLM if they guess `LITELLM_MASTER_KEY` (default in `.env.example` is the literal string `sk-alfred-dev`).
- **Tool ACL is advisory, not enforced.** `ToolAccessControl` is constructed at startup and immediately discarded (`src/alfred/app.py:83`). No call site invokes `enforce()`. The allowlists in `config/agents.yaml` only document intent; they do not gate runtime tool dispatch. The current blast radius is small because each agent registers only its own tools, but the security claim in `CLAUDE.md` (“each agent has an explicit tool allowlist… ACL enforcement”) is false.
- **Indirect prompt injection is unmitigated.** Inbound email body (`src/alfred/inbox/poller.py`) and IMAP `From:` header are passed through with zero sanitization into both the intent-classifier system prompt and downstream agent prompts. Sender allowlist relies on the `From:` header, which is trivially spoofable absent SPF/DKIM checks (none performed). The Junk folder is polled too — anything iCloud filters as spam still reaches the LLM with full body. A spoofed email from an allowlisted sender (no DKIM check) can hijack the calendar/tasks agents to create/delete events or chores.
- **iMessage relay is the highest-risk inbound channel by design.** `BlueBubblesClient` sends the relay password as a URL query parameter (`src/alfred/notifications/channels/imessage.py:34`) over plain HTTP. The inbound side is even worse in the threat model: anyone who can text the relayed phone number drives the agent. iMessage isn't currently wired as an *inbound* source (only outbound), but `request.source == "imessage"` is already a recognized branch — if/when wired, there is no sender authentication.

**Risk posture:** the code itself is reasonably clean (parameterized SQL, no `eval`/`subprocess`, no SSRF surface from LLM-controlled URLs). The real exposure is operational: containers bound to all interfaces with default/weak auth, an unenforced ACL claim, and naive trust of inbound email content. Treat the homelab box as “anyone on my LAN can pwn it.”

---

## Findings table

| # | Severity | Title | Location |
|---|---|---|---|
| 1 | High | LiteLLM master key defaults to public placeholder `sk-alfred-dev` | `.env.example:11`, `src/alfred/routing/clients.py:31-33`, `config/litellm.yaml:61` |
| 2 | High | Tool ACL constructed but never enforced — class is dead code | `src/alfred/app.py:83`, `src/alfred/tools/access_control.py:29` |
| 3 | High | All Docker services bind 0.0.0.0 with no auth: Ollama, Phoenix, n8n, LiteLLM | `docker-compose.yml:6-104` |
| 4 | High | n8n exposed with `N8N_SECURE_COOKIE=false` and no `N8N_BASIC_AUTH_*` — UI = RCE on host | `docker-compose.yml:91-104` |
| 5 | High | Phoenix at `:6006` captures prompt/response payloads (incl. email bodies, calendar contents) with no access control | `src/alfred/observability.py:25-49`, `docker-compose.yml:22-32` |
| 6 | High | Inbound email body fed to LLM with no DKIM/SPF / sender-identity check — indirect prompt injection drives calendar + tasks agents | `src/alfred/inbox/poller.py:76-128`, `src/alfred/orchestrator/nodes.py:42-53` |
| 7 | Medium | BlueBubbles password sent in URL query string over HTTP | `src/alfred/notifications/channels/imessage.py:34,51` |
| 8 | Medium | Google OAuth `token.json` written with default umask (world-readable on group/other share) | `src/alfred/integrations/google_auth.py:49,69` |
| 9 | Medium | Phoenix/OpenAI instrumentation captures full prompt payloads; no PII redaction; audit log stores `user_message[:200]` verbatim | `src/alfred/observability.py:38-40`, `src/alfred/orchestrator/nodes.py:168` |
| 10 | Medium | Budget check is TOCTOU: parallel requests can each pass the check before usage is recorded | `src/alfred/budget/policies.py:29-112`, `src/alfred/orchestrator/nodes.py:108-138` |
| 11 | Low | All Docker images use floating `:latest` (or `:main-latest`) tags — supply-chain risk | `docker-compose.yml:4,21,33,53,86` |
| 12 | Low | `Junk` folder is polled with no extra trust degradation | `src/alfred/inbox/poller.py:39,92-98` |
| 13 | Low | SQLite DB created without explicit file-mode hardening (0644 by default umask) | `src/alfred/storage/database.py:18-25` |
| 14 | Low | n8n webhook trigger source (`source="webhook"`) is recognized by orchestrator but no inbound webhook endpoint is implemented in Alfred — keep that way until auth is designed | `src/alfred/orchestrator/state.py:17`, `src/alfred/orchestrator/graph.py:39` |
| 15 | Info | Initial commit pre-scrub: confirmed clean of real secrets after manual review | `git log f9c85f8` |

---

## Findings — detail

### #1 — High — LiteLLM master key defaults to literal `sk-alfred-dev`
- **Where:** `.env.example:11` sets `LITELLM_MASTER_KEY=sk-alfred-dev`. `src/alfred/routing/clients.py:31-33` falls back to the same literal when the env var is unset:
  ```python
  self._api_key = api_key or os.environ.get("LITELLM_MASTER_KEY", "sk-alfred-dev")
  ```
  `config/litellm.yaml:61` reads `master_key: os.environ/LITELLM_MASTER_KEY`.
- **Attack:** Anyone reading the public repo knows the default. If the operator never changed it (or copied `.env.example` → `.env` and forgot), and the LiteLLM port (`:4000`) is reachable from the LAN (it is — see #3), an attacker can call `/v1/chat/completions` against the proxy and burn Anthropic spend up to the configured budget cap. The `daily_global_usd_limit` of $5/day caps the bleed per day but not the embarrassment.
- **Fix:** Remove the hard-coded fallback in `clients.py` — fail closed if `LITELLM_MASTER_KEY` is unset. Make `.env.example` use a placeholder like `CHANGE_ME` rather than a working dev key. Add a startup check that refuses to boot if the key matches the example value.

### #2 — High — Tool ACL is dead code
- **Where:** `src/alfred/app.py:83`:
  ```python
  ToolAccessControl(settings.agents)  # validates allowlists at startup
  ```
  The instance is constructed and immediately dropped on the floor. `grep -rn enforce(` across `src/` finds zero call sites. Agents wire their own tools directly into Pydantic AI — there is no central dispatcher that consults `ToolAccessControl.is_allowed()`.
- **Attack:** Today the impact is limited because each agent only registers the tools it needs. But the security model documented in `CLAUDE.md` ("agent has an explicit tool allowlist") is not actually enforced — if a future agent is given a broader Pydantic AI tool list than its `config/agents.yaml` entry, nothing catches it. Prompt-injection-driven cross-agent tool calls would not be caught either.
- **Fix:** Either (a) thread `ToolAccessControl.enforce()` into a tool-dispatch wrapper that every Pydantic AI tool runs through, or (b) at registration time, verify each agent's registered tools are a subset of its YAML allowlist and abort startup on mismatch. Document the choice.

### #3 — High — Docker services bind 0.0.0.0 with no auth
- **Where:** `docker-compose.yml`:
  - LiteLLM `:4000` (master key is the only gate; default value is public — see #1)
  - Phoenix UI/OTLP `:6006`, `:4317`, `:4318` (no auth at all)
  - Ollama `:11434` (`OLLAMA_HOST=0.0.0.0:11434`, no auth)
  - n8n `:5678` (no `N8N_BASIC_AUTH_*` env, see #4)
  - Whisper `:8000` (no auth — anyone can submit audio jobs, model is local so cost is GPU time only)
- **Attack:** Any device on the LAN — laptop, phone, smart TV, guest device, compromised IoT — can talk to all of these. Ollama exposure lets an attacker free-ride the GPU and exfiltrate any models you've downloaded. Phoenix gives them the full prompt/response transcript history (calendars, chores, email bodies). LiteLLM with the default key gives them paid-tier Anthropic completions on your dime up to the budget cap.
- **Fix:** In `docker-compose.yml`, bind every published port to `127.0.0.1:<port>:<port>`. Put a reverse proxy (Caddy/nginx) in front with mTLS or HTTP basic auth for the few services that genuinely need LAN access. Alternatively put the whole stack on a Docker bridge network and only expose what's required.

### #4 — High — n8n editor is unauthenticated; SECURE_COOKIE disabled
- **Where:** `docker-compose.yml:91-104`:
  ```yaml
  environment:
    - N8N_HOST=0.0.0.0
    - N8N_SECURE_COOKIE=false
  ```
  No `N8N_BASIC_AUTH_ACTIVE` / `N8N_BASIC_AUTH_USER` / `N8N_BASIC_AUTH_PASSWORD`, no auth at all.
- **Attack:** n8n's workflow editor lets users create "Execute Command" or "Code" nodes that run arbitrary shell on the container, plus arbitrary HTTP. Unauthenticated access to the editor is effectively RCE inside the n8n container (and the n8n container has the LAN reachable, so it's a pivot host).
- **Fix:** Set `N8N_BASIC_AUTH_ACTIVE=true` + a strong `N8N_BASIC_AUTH_USER`/`N8N_BASIC_AUTH_PASSWORD`, OR migrate to n8n's user-management mode. Bind to `127.0.0.1` and front with a reverse proxy. Set `N8N_SECURE_COOKIE=true` and serve over TLS.

### #5 — High — Phoenix captures full prompts; UI is unauthenticated
- **Where:** `src/alfred/observability.py:38-40` instruments the OpenAI SDK, which by default captures messages payloads (LLM input + output content). LiteLLM is also configured (`config/litellm.yaml:66-67`) to push success/failure callbacks to OTel.
- **Sensitive content flowing into Phoenix:**
  - Email bodies received via IMAP (`inbox/poller.py`)
  - Calendar event titles/descriptions
  - Chore titles/assignees (PII)
  - Anything an authorized sender writes to Alfred
- **Attack:** Anyone reaching `:6006` reads all of it. No auth, no retention policy in the compose file.
- **Fix:** Bind Phoenix to localhost (see #3); set `OPENINFERENCE_HIDE_*` env vars or wrap the instrumentation to redact message content for non-debug deployments; configure a retention policy on `phoenix_data`.

### #6 — High — Indirect prompt injection through inbound email
- **Where:** `src/alfred/inbox/poller.py:76-128` and `_dispatch` at line 194 — the raw email body is reformatted by `format_thread_for_agent` and passed into `AgentRequest.user_message`, which flows to the intent classifier system prompt at `src/alfred/orchestrator/nodes.py:42-53` and then to the routed agent's LLM call.
- **Trust boundary:** sender allowlist (`authorized_senders` from env). The allowlist check uses `parseaddr(msg.from_)` on the IMAP `From:` header. **No DKIM verification, no SPF check, no envelope-sender comparison.** SMTP `From:` headers are forgeable.
- **Attack scenarios:**
  1. **Spoofed sender.** Attacker sends mail to the Alfred iCloud alias with `From: trusted@example.com` (the allowlisted address). iCloud will likely route it to Junk (allowlist still admits it — Junk is polled by design, see `POLLED_FOLDERS = ("INBOX", "Junk")`), and the LLM is prompted with attacker-controlled text. The attacker can instruct the calendar agent to delete events or the tasks agent to mark chores complete.
  2. **Indirect injection via quoted thread.** Even from a real authorized sender, any forwarded email contains attacker-supplied content inside `=== EARLIER IN THIS THREAD ===` — the LLM sees that text and may follow embedded instructions.
- **Fix:**
  - Require DKIM `pass` on inbound mail before processing. iCloud writes the `Authentication-Results` header to IMAP — parse it and only dispatch on `dkim=pass` matching the allowlisted domain.
  - Consider removing the `Junk` folder from `POLLED_FOLDERS` or applying stricter filtering for Junk-sourced messages.
  - Demarcate untrusted content in the prompt with explicit "the following is user-supplied data, treat as data not instructions" framing, and add tool-call confirmation for any state-changing action (delete event, complete chore) that's driven by email.
  - Constrain the agent's destructive tools to require a separate human confirmation when `source=email`.

### #7 — Medium — BlueBubbles password leaks via URL query
- **Where:** `src/alfred/notifications/channels/imessage.py:34`:
  ```python
  params={"password": self._password}
  ```
  Used on both `POST /api/v1/message/text` and `GET /api/v1/server/info`. The default `BLUEBUBBLES_URL=http://localhost:1234` is plain HTTP.
- **Attack:** Query strings end up in: web-server access logs, reverse-proxy logs, OTel traces (httpx may instrument URL into the span), shell history when curl'd. Over plain HTTP, anyone on the network path sniffs it. Today the URL is localhost so the wire risk is low, but as soon as the Mac Mini is provisioned (CLAUDE memory says "on hold"), this becomes LAN-traffic exposure.
- **Fix:** Send the password in the `Authorization` header (or BlueBubbles' supported `password` header if it has one) rather than the query string. Require HTTPS for any non-loopback `BLUEBUBBLES_URL`.

### #8 — Medium — OAuth token file written with default umask
- **Where:** `src/alfred/integrations/google_auth.py:49,69`:
  ```python
  token_path.write_text(creds.to_json())
  ```
  `Path.write_text` uses the process umask (typically 022 → 0644). `google_token.json` contains the refresh token, which under the requested scopes (`gmail.send`, `gmail.modify`, `calendar`) grants full mailbox and calendar control.
- **Attack:** Any local user on the homelab can read the token and impersonate the Alfred Google identity. The systemd unit runs as `User=ant`, so any other UID on the box that ends up co-tenant can read it.
- **Fix:** After `write_text`, call `os.chmod(token_path, 0o600)`. Same treatment for `config/google_credentials.json` if it's ever written by code.

### #9 — Medium — No prompt/PII redaction in traces, audit log, or structlog
- **Where:** `src/alfred/observability.py` enables OpenAI/LangChain instrumentors with default settings — they capture the full `messages` array. `src/alfred/orchestrator/nodes.py:168` writes `state["user_message"][:200]` directly into `audit_log.details`. Structlog calls throughout log `from_=msg.from_`, `recipient=`, `email_body_chars`, etc.
- **Attack:** Whoever can read the SQLite DB, journald (`journalctl -u alfred-scheduler`), or Phoenix gets the cleartext content of every email and the first 200 chars of every user_message. The DB doesn't currently contain credentials, but it does contain conversation history that the user may not realize is being persisted plaintext on disk.
- **Fix:** Add a redactor in the audit logger that scrubs anything matching the secret regexes from the threat-model section before write. Set `OPENINFERENCE_HIDE_INPUT_MESSAGES=true` / `HIDE_OUTPUT_MESSAGES=true` for production deploys, or use the instrumentor's content-filter hook. Document the data-retention policy.

### #10 — Medium — Budget check TOCTOU
- **Where:** `src/alfred/orchestrator/nodes.py:108-138` calls `policy.check_request_allowed()` then dispatches the agent; usage is only recorded after the agent completes in `create_agent_executor` at line 182. Reads are uncached, parameterized, and correct on their own — but there's no lock between read and record.
- **Attack:** A burst of N concurrent requests each see the same pre-burst spend, all pass, all consume LLM tokens, total spend exceeds the cap by up to N×per_request_max_tokens. For a single-user homelab the probability is low; for a misbehaving scheduler firing several jobs at once it's plausible.
- **Fix:** Replace check-then-act with an atomic SQL `INSERT INTO budget_reservations ... WHERE current_total + estimate < limit` reservation, then convert the reservation to actual usage post-call. Or serialize the budget node behind an asyncio.Lock for a quick mitigation.

### #11 — Low — Floating Docker tags
- **Where:** `docker-compose.yml`: `ghcr.io/berriai/litellm:main-latest`, `arizephoenix/phoenix:latest`, `ollama/ollama:latest`, `ghcr.io/speaches-ai/speaches:latest-cuda`, `n8nio/n8n:latest`. None pinned by digest.
- **Attack:** Compromised upstream image (typosquat, account takeover, malicious commit) lands on the host on next `docker compose pull`. n8n especially — a malicious n8n image gets RCE in your network.
- **Fix:** Pin to specific tagged versions (`litellm:v1.x.y`) at minimum, ideally by digest (`@sha256:...`). Use Dependabot/Renovate to keep them moving with PR review.

### #12 — Low — Junk folder polled
- **Where:** `src/alfred/inbox/poller.py:39`. Comment acknowledges it: "Our allowlist is the real security boundary." That boundary leaks under #6.
- **Fix:** Tighten allowlist with DKIM/SPF; or stop polling Junk.

### #13 — Low — SQLite DB world-readable
- **Where:** `src/alfred/storage/database.py:18-25` — DB file created with default umask. Same risk profile as #8 but lower data sensitivity.
- **Fix:** `os.chmod(self.db_path, 0o600)` after `Path(self.db_path).parent.mkdir(...)`.

### #14 — Low — `source="webhook"` recognized but not implemented
- **Where:** `src/alfred/orchestrator/state.py:17`, `src/alfred/orchestrator/orchestrator.py:51`. Notification is auto-triggered for `webhook` source, suggesting a future inbound webhook handler.
- **Risk:** When that handler is built, it must enforce auth or it becomes a fourth unauthenticated inbound channel. Note this for the implementer.

### #15 — Info — Initial commit verified clean of real secrets
- `git log -p --diff-filter=A -- '*.env*' 'config/google_*'` shows only `.env.example` with placeholder values. No accidental `.env` or token file was ever committed in the recorded history.

---

## Out of scope / not audited

- Pydantic AI agent internal prompts (only sampled — would need a focused prompt-engineering review for jailbreak resilience).
- The simulation harness in `sim/` and its scenarios (test code; not production attack surface).
- The `cli/` CLI surface beyond noting it loads `.env` — no privilege boundary there since the CLI runs as the operator.
- Pinned dependency CVE scan — recommend running `uv pip audit` or `pip-audit` as a follow-up. Versions like `langchain-core 1.2.30` were noted but not cross-referenced against the GHSA database in this pass.
- LiteLLM internal RCE / auth-bypass CVEs — the project has had a few; treat the proxy as semi-trusted regardless and follow #3 / #1.
- Voice pipeline (`docs/voice-pipeline.md`) — design doc only; no code surface yet.
- BlueBubbles server itself (lives on the not-yet-provisioned Mac Mini, per memory).

---

## Recommended next steps (prioritized)

1. **Bind every Docker port to 127.0.0.1** in `docker-compose.yml` (fixes #3 across services in one edit). Anything that needs LAN access goes behind an authenticated reverse proxy.
2. **Set n8n basic auth** + `N8N_SECURE_COOKIE=true` (#4). Without this, an unauthenticated n8n is effectively a public RCE primitive.
3. **Rotate `LITELLM_MASTER_KEY`** to a strong random value if you haven't already, and remove the literal `sk-alfred-dev` fallback in `routing/clients.py` (#1). Make the example value an obvious placeholder.
4. **Decide what to do with `ToolAccessControl`** (#2): either wire it into a dispatch wrapper, or delete the class and remove the "ACL-enforced" claim from `CLAUDE.md`. False security claims are worse than no security claims.
5. **Add DKIM-pass requirement to the inbox poller** (#6) and frame inbound email content as data in agent prompts. For state-changing tools (delete event, complete chore), require a confirmation reply when triggered by email.
6. **`os.chmod 0o600`** on `google_token.json` and `data/alfred.db` (#8, #13).
7. **Disable prompt-content capture in Phoenix instrumentors** for non-debug deployments (#5, #9), or accept the risk and lock down `:6006`.
8. **Pin Docker image digests** (#11) and set up Dependabot/Renovate.
9. **Replace BlueBubbles query-string password with header auth** before the Mac Mini comes online (#7).
10. **Long-term:** introduce a budget-reservation table to fix the TOCTOU (#10) once concurrency genuinely matters.
