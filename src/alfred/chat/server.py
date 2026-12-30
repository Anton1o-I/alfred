"""FastAPI app for Alfred's web chat — a separate process/port from the
n8n routine-trigger API (`scaffold/http/server.py`).

Deliberately kept separate: the trigger API's trust boundary is "n8n,
shared machine token"; this one's is "a family member, over Tailscale,
HTTP Basic." Merging them onto one port would widen what the trigger
API exposes once this is reachable over Tailscale, for no benefit.

Routes:
  GET  /            — the chat page (inline HTML/JS, no build step)
  POST /api/chat    — {session_id, message} -> {reply}
  GET  /healthz     — liveness, no auth

Network exposure is out of this module's hands by design — it binds to
127.0.0.1 like everything else on the box (see cli/main.py's
`chat-serve` command); reaching it from another device is a `tailscale
serve` concern, not an application one.
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

import structlog
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from alfred.chat.session import SessionStore, compose_prompt
from scaffold.core.constants import RequestSource
from scaffold.core.models import AgentRequest

if TYPE_CHECKING:
    from alfred.app import App

log = structlog.get_logger()


class ChatRequestBody(BaseModel):
    session_id: str
    message: str


class ChatReplyBody(BaseModel):
    reply: str


def create_chat_app(app: App, username: str, password: str) -> FastAPI:
    """Build the chat FastAPI app bound to an already-wired Alfred App."""
    if not username or not password:
        raise ValueError(
            "create_chat_app requires non-empty username/password; set "
            "ALFRED_CHAT_USER and ALFRED_CHAT_PASSWORD in .env"
        )

    security = HTTPBasic()
    store = SessionStore()

    def _require_auth(
        credentials: HTTPBasicCredentials = Depends(security),  # noqa: B008 — idiomatic FastAPI
    ) -> None:
        # secrets.compare_digest — a plain == leaks timing information
        # proportional to how many leading characters matched, which is
        # exactly the kind of oracle you don't want on a login check.
        valid_user = secrets.compare_digest(credentials.username, username)
        valid_pass = secrets.compare_digest(credentials.password, password)
        if not (valid_user and valid_pass):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="invalid credentials",
                headers={"WWW-Authenticate": "Basic"},
            )

    fastapi_app = FastAPI(
        title="Alfred Chat",
        docs_url=None,
        redoc_url=None,
    )

    @fastapi_app.get("/healthz")
    async def healthz() -> dict[str, object]:
        return {"status": "ok", "active_sessions": store.active_session_count()}

    @fastapi_app.get("/", response_class=HTMLResponse)
    async def index(_: None = Depends(_require_auth)) -> str:
        return _CHAT_PAGE

    @fastapi_app.post("/api/chat", response_model=ChatReplyBody)
    async def chat(
        body: ChatRequestBody,
        _: None = Depends(_require_auth),
    ) -> ChatReplyBody:
        message = body.message.strip()
        if not message:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty message")

        session = await store.get_or_create(body.session_id)
        prompt = compose_prompt(session, message)

        request = AgentRequest(
            user_message=prompt,
            source=RequestSource.CHAT,
            conversation_id=body.session_id,
        )
        log.info("chat_message_received", session_id=body.session_id[:8])
        response = await app.orchestrator.handle(request)

        # Append the raw exchange, not the composed prompt — composition
        # happens fresh at call time from the stored raw turns.
        await store.append(body.session_id, "user", message)
        await store.append(body.session_id, "assistant", response.message)

        return ChatReplyBody(reply=response.message)

    return fastapi_app


_CHAT_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Alfred</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&family=Karla:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap');

  :root {
    --cream: #f6f1e6;
    --cream-raised: #fbf8f1;
    --sage: #6b7a5c;
    --sage-tint: #e2e7da;
    --sage-text: #44523a;
    --copper: #b1662f;
    --copper-deep: #8c4f23;
    --ink: #332c22;
    --ink-muted: #6b6151;
    --border: #e3d9c4;
    --focus-ring: #8c4f23;
  }

  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --cream: #211d17; --cream-raised: #2b2620; --sage: #9faf8c;
      --sage-tint: #333a2c; --sage-text: #c7d4b8; --copper: #d98a4e;
      --copper-deep: #f0a564; --ink: #ede6d6; --ink-muted: #b8ad98;
      --border: #3c3529; --focus-ring: #d98a4e;
    }
  }
  :root[data-theme="dark"] {
    --cream: #211d17; --cream-raised: #2b2620; --sage: #9faf8c;
    --sage-tint: #333a2c; --sage-text: #c7d4b8; --copper: #d98a4e;
    --copper-deep: #f0a564; --ink: #ede6d6; --ink-muted: #b8ad98;
    --border: #3c3529; --focus-ring: #d98a4e;
  }

  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: var(--cream); color: var(--ink);
    font-family: "Karla", system-ui, sans-serif; }

  #app { display: flex; flex-direction: column; height: 100dvh; max-width: 640px;
    margin: 0 auto; background: var(--cream); }

  header { display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 18px 22px; border-bottom: 2px solid var(--copper); flex-shrink: 0; }
  .wordmark { display: flex; align-items: baseline; gap: 9px; }
  .wordmark h1 { font-family: "Fraunces", Georgia, serif; font-optical-sizing: auto;
    font-weight: 600; font-size: 1.5rem; letter-spacing: -0.01em; margin: 0; color: var(--ink); }
  .wordmark .tag { font-size: 0.72rem; letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--ink-muted); }
  .status { display: flex; align-items: center; gap: 7px; font-size: 0.78rem;
    color: var(--ink-muted); }
  .status .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--sage);
    box-shadow: 0 0 0 3px var(--sage-tint); }

  main { flex: 1; overflow-y: auto; padding: 22px; display: flex; flex-direction: column;
    gap: 16px; }
  .row { display: flex; flex-direction: column; max-width: 82%; gap: 4px; }
  .row.user { align-self: flex-end; align-items: flex-end; }
  .row.alfred { align-self: flex-start; align-items: flex-start; }
  .bubble { padding: 11px 15px; font-size: 0.97rem; line-height: 1.48; text-wrap: pretty;
    white-space: pre-wrap; }
  .row.user .bubble { background: var(--sage-tint); color: var(--sage-text);
    border-radius: 10px 10px 2px 10px; }
  .row.alfred .bubble { background: var(--cream-raised); border: 1px solid var(--border);
    border-left: 3px solid var(--copper); border-radius: 2px 10px 10px 10px; }
  .meta { font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 0.68rem;
    letter-spacing: 0.02em; color: var(--ink-muted); padding: 0 4px; }

  .thinking { display: inline-flex; align-items: center; gap: 4px; padding: 2px 4px; }
  .thinking span { width: 5px; height: 5px; border-radius: 50%; background: var(--copper);
    opacity: 0.35; animation: pulse 1.1s infinite ease-in-out; }
  .thinking span:nth-child(2) { animation-delay: 0.15s; }
  .thinking span:nth-child(3) { animation-delay: 0.3s; }
  @keyframes pulse {
    0%, 80%, 100% { opacity: 0.25; transform: scale(0.85); }
    40% { opacity: 1; transform: scale(1); }
  }
  .cursor { display: inline-block; width: 2px; height: 1em; background: var(--copper);
    margin-left: 1px; vertical-align: text-bottom;
    animation: blink 0.9s steps(1) infinite; }
  @keyframes blink { 50% { opacity: 0; } }

  .error .bubble { border-left-color: #b23b3b; }

  footer { flex-shrink: 0; padding: 14px 22px 20px; border-top: 1px solid var(--border); }
  form { display: flex; gap: 10px; align-items: flex-end; }
  textarea { flex: 1; resize: none; border: 1px solid var(--border); border-radius: 8px;
    background: var(--cream-raised); color: var(--ink); font-family: "Karla", system-ui, sans-serif;
    font-size: 0.95rem; padding: 10px 13px; line-height: 1.4; max-height: 120px; }
  textarea:focus { outline: 2px solid var(--focus-ring); outline-offset: 1px; }
  button[type="submit"] { width: 42px; height: 42px; border-radius: 50%; border: none;
    background: var(--copper); color: var(--cream-raised); font-size: 1.1rem; cursor: pointer;
    flex-shrink: 0; transition: background 0.15s ease; }
  button[type="submit"]:hover { background: var(--copper-deep); }
  button[type="submit"]:disabled { opacity: 0.5; cursor: default; }
  button[type="submit"]:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }
  .hint { margin: 8px 2px 0; font-size: 0.72rem; color: var(--ink-muted); }

  @media (prefers-reduced-motion: reduce) { .thinking span, .cursor { animation: none; } }
</style>
</head>
<body>
<div id="app">
  <header>
    <div class="wordmark"><h1>Alfred</h1><span class="tag">household</span></div>
    <div class="status"><span class="dot"></span> online</div>
  </header>
  <main id="thread"></main>
  <footer>
    <form id="composer">
      <textarea id="input" rows="1"
        placeholder="Add a chore, move a meeting, ask what's today…"></textarea>
      <button type="submit" aria-label="Send">&rarr;</button>
    </form>
    <p class="hint">This session only — closing the tab clears it.</p>
  </footer>
</div>
<script>
  const sessionId = crypto.randomUUID();
  const thread = document.getElementById('thread');
  const form = document.getElementById('composer');
  const input = document.getElementById('input');
  const sendBtn = form.querySelector('button[type="submit"]');

  function timeNow() {
    return new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  }

  function addRow(role, text) {
    const row = document.createElement('div');
    row.className = 'row ' + role;
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    bubble.textContent = text;
    row.appendChild(bubble);
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = (role === 'user' ? 'you' : 'alfred') + ' · ' + timeNow();
    row.appendChild(meta);
    thread.appendChild(row);
    thread.scrollTop = thread.scrollHeight;
    return { row, bubble, meta };
  }

  function addThinking() {
    const row = document.createElement('div');
    row.className = 'row alfred';
    const bubble = document.createElement('div');
    bubble.className = 'bubble thinking';
    bubble.innerHTML = '<span></span><span></span><span></span>';
    row.appendChild(bubble);
    thread.appendChild(row);
    thread.scrollTop = thread.scrollHeight;
    return { row, bubble };
  }

  function revealInto(bubble, fullText, onDone) {
    bubble.classList.remove('thinking');
    bubble.innerHTML = '<span class="typed"></span><span class="cursor"></span>';
    const typed = bubble.querySelector('.typed');
    let i = 0;
    const step = () => {
      if (i >= fullText.length) {
        bubble.querySelector('.cursor')?.remove();
        onDone?.();
        return;
      }
      const chunk = Math.random() < 0.3 ? 2 : 1;
      typed.textContent += fullText.slice(i, i + chunk);
      i += chunk;
      thread.scrollTop = thread.scrollHeight;
      setTimeout(step, 10 + Math.random() * 14);
    };
    step();
  }

  async function sendMessage(text) {
    addRow('user', text);
    const { bubble } = addThinking();
    sendBtn.disabled = true;
    try {
      const resp = await fetch('/api/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, message: text }),
      });
      if (!resp.ok) {
        const detail = await resp.text();
        throw new Error('HTTP ' + resp.status + ': ' + detail);
      }
      const data = await resp.json();
      revealInto(bubble, data.reply, () => {
        const meta = document.createElement('div');
        meta.className = 'meta';
        meta.textContent = 'alfred · ' + timeNow();
        bubble.parentElement.appendChild(meta);
      });
    } catch (err) {
      bubble.parentElement.classList.add('error');
      bubble.classList.remove('thinking');
      bubble.textContent = "Couldn't reach Alfred — " + err.message;
    } finally {
      sendBtn.disabled = false;
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = '';
    sendMessage(text);
  });

  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
</script>
</body>
</html>
"""
