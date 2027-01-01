"""FastAPI app for Alfred's web chat — a separate process/port from the
n8n routine-trigger API (`scaffold/http/server.py`).

Deliberately kept separate: the trigger API's trust boundary is "n8n,
shared machine token"; this one's is "a family member, identified by
Tailscale." Merging them onto one port would widen what the trigger
API exposes once this is reachable over Tailscale, for no benefit.

Routes:
  GET  /            — the chat page (inline HTML/JS, no build step)
  POST /api/chat    — {session_id, message} -> {reply}
  POST /api/chat/stream — same body -> SSE: progress events, then reply or error
  GET  /api/help    — what Alfred can do, for the intro on an empty chat
  GET  /healthz     — liveness, no auth

Network exposure is out of this module's hands by design — it binds to
127.0.0.1 like everything else on the box (see cli/main.py's
`chat-serve` command); reaching it from another device is a `tailscale
serve` concern, not an application one.

There is no login of our own. Tailscale Serve sets `Tailscale-User-Login`
on each request and discards any value the client sent, so the header can be
trusted only while this app is reachable solely through Serve. Binding wider
than loopback would let anyone claim to be anyone.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from typing import TYPE_CHECKING

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from alfred.agents.help.agent import help_topics
from alfred.chat.session import SessionStore
from alfred.chat.turns import TurnRunner

if TYPE_CHECKING:
    from alfred.app import App

LOGIN_HEADER = "Tailscale-User-Login"


class ChatRequestBody(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(max_length=8_000)


class HelpTopicBody(BaseModel):
    title: str
    summary: str
    examples: list[str]
    not_yet: str


class ChatReplyBody(BaseModel):
    reply: str


def _clean_message(body: ChatRequestBody) -> str:
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="empty message")
    return message


def parse_logins(raw: str) -> frozenset[str]:
    """Split a comma-separated list of Tailscale logins, ignoring case and blanks."""
    return frozenset(login.strip().lower() for login in raw.split(",") if login.strip())


def create_chat_app(app: App, allowed_logins: Collection[str]) -> FastAPI:
    """Build the chat FastAPI app bound to an already-wired Alfred App."""
    if not allowed_logins:
        raise ValueError(
            "create_chat_app requires at least one allowed login; set "
            "ALFRED_CHAT_ALLOWED_LOGINS in .env"
        )

    store = SessionStore()
    turns = TurnRunner(app, store)

    def _require_member(request: Request) -> None:
        login = request.headers.get(LOGIN_HEADER, "").strip().lower()
        if login not in allowed_logins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="This Tailscale account is not on Alfred's allowed list.",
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
    async def index(_: None = Depends(_require_member)) -> str:
        return _CHAT_PAGE

    @fastapi_app.get("/api/help", response_model=list[HelpTopicBody])
    async def intro_topics(_: None = Depends(_require_member)) -> list[HelpTopicBody]:
        return [
            HelpTopicBody(
                title=i.title, summary=i.summary, examples=list(i.examples), not_yet=i.not_yet
            )
            for i in help_topics(app.agent_registry)
        ]

    @fastapi_app.post("/api/chat", response_model=ChatReplyBody)
    async def chat(
        body: ChatRequestBody,
        _: None = Depends(_require_member),
    ) -> ChatReplyBody:
        return ChatReplyBody(reply=await turns.run(body.session_id, _clean_message(body)))

    @fastapi_app.post("/api/chat/stream")
    async def chat_stream(
        body: ChatRequestBody,
        _: None = Depends(_require_member),
    ) -> StreamingResponse:
        message = _clean_message(body)

        async def events() -> AsyncIterator[str]:
            async for event in turns.stream(body.session_id, message):
                yield f"data: {event.model_dump_json()}\n\n"

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store"},
        )

    return fastapi_app


_CHAT_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Alfred</title>
<style>
  @import url('https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600&family=Karla:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap');

  /* Atino's website palette. The site has no dark mode; dark uses its green ramp. */
  :root {
    --ground: #f5efe0;
    --raised: #ffffff;
    --accent: #3d6849;
    --accent-deep: #2d4a34;
    --on-accent: #ffffff;
    --gold: #d4a853;
    --user-bg: #2d4a34;
    --user-text: #f5efe0;
    --ink: #1b2a1e;
    --ink-muted: #55554e;
    --border: #eae3d2;
    --error: #c45b4a;
  }

  @media (prefers-color-scheme: dark) {
    :root:not([data-theme="light"]) {
      --ground: #0f1a12; --raised: #1b2a1e; --accent: #8fbd7e;
      --accent-deep: #c2d9b8; --on-accent: #0f1a12; --gold: #d4a853;
      --user-bg: #2d4a34; --user-text: #e8f0e5; --ink: #f5efe0;
      --ink-muted: #a9b8a4; --border: #2d4a34; --error: #e08170;
    }
  }
  :root[data-theme="dark"] {
    --ground: #0f1a12; --raised: #1b2a1e; --accent: #8fbd7e;
    --accent-deep: #c2d9b8; --on-accent: #0f1a12; --gold: #d4a853;
    --user-bg: #2d4a34; --user-text: #e8f0e5; --ink: #f5efe0;
    --ink-muted: #a9b8a4; --border: #2d4a34; --error: #e08170;
  }

  * { box-sizing: border-box; }
  html, body { height: 100%; margin: 0; background: var(--ground); color: var(--ink);
    font-family: "Karla", system-ui, sans-serif; }

  #app { display: flex; flex-direction: column; height: 100dvh; max-width: 640px;
    margin: 0 auto; background: var(--ground); }

  header { display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 18px 22px; border-bottom: 2px solid var(--gold); flex-shrink: 0; }
  .wordmark { display: flex; align-items: baseline; gap: 9px; }
  .wordmark h1 { font-family: "Fraunces", Georgia, serif; font-optical-sizing: auto;
    font-weight: 600; font-size: 1.5rem; letter-spacing: -0.01em; margin: 0; color: var(--ink); }
  .wordmark .tag { font-size: 0.72rem; letter-spacing: 0.08em; text-transform: uppercase;
    color: var(--ink-muted); }

  .actions { display: flex; gap: 8px; }
  .actions .help { white-space: nowrap; }
  @media (max-width: 440px) { .wordmark .tag { display: none; } }

  main { flex: 1; overflow-y: auto; padding: 22px; display: flex; flex-direction: column;
    gap: 16px; }
  .row { display: flex; flex-direction: column; max-width: 82%; gap: 4px; }
  .row.user { align-self: flex-end; align-items: flex-end; }
  .row.alfred { align-self: flex-start; align-items: flex-start; }
  .bubble { padding: 11px 15px; font-size: 0.97rem; line-height: 1.48; text-wrap: pretty;
    white-space: pre-wrap; overflow-wrap: anywhere; }
  .row.user .bubble { background: var(--user-bg); color: var(--user-text);
    border-radius: 10px 10px 2px 10px; }
  .row.alfred .bubble { background: var(--raised); border: 1px solid var(--border);
    border-left: 3px solid var(--gold); border-radius: 2px 10px 10px 10px; }
  .meta { font-family: "IBM Plex Mono", ui-monospace, monospace; font-size: 0.68rem;
    letter-spacing: 0.02em; color: var(--ink-muted); padding: 0 4px; }

  .thinking { display: inline-flex; align-items: center; gap: 4px; }
  .bubble.thinking { padding: 14px 15px; }
  .thinking span { width: 5px; height: 5px; border-radius: 50%; background: var(--gold);
    opacity: 0.35; animation: pulse 1.1s infinite ease-in-out; }
  .thinking span:nth-child(2) { animation-delay: 0.15s; }
  .thinking span:nth-child(3) { animation-delay: 0.3s; }
  @keyframes pulse {
    0%, 80%, 100% { opacity: 0.25; transform: scale(0.85); }
    40% { opacity: 1; transform: scale(1); }
  }
  .cursor { display: inline-block; width: 2px; height: 1em; background: var(--gold);
    margin-left: 1px; vertical-align: text-bottom;
    animation: blink 0.9s steps(1) infinite; }
  @keyframes blink { 50% { opacity: 0; } }

  .intro { display: flex; flex-direction: column; gap: 18px; }
  .intro h2 { font-family: "Fraunces", Georgia, serif; font-weight: 600; font-size: 1.25rem;
    margin: 0; }
  .intro h3 { font-size: 0.97rem; font-weight: 600; margin: 0 0 2px; }
  .intro p { margin: 0; font-size: 0.88rem; line-height: 1.45; color: var(--ink-muted); }
  .chips { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 6px; }
  .chip { font: inherit; font-size: 0.88rem; text-align: left; line-height: 1.35;
    padding: 8px 12px; border: 1px solid var(--border); border-radius: 8px;
    background: var(--raised); color: var(--ink); cursor: pointer; }
  .chip:hover { border-color: var(--accent); }
  .chip:focus-visible, .help:focus-visible { outline: 2px solid var(--accent);
    outline-offset: 2px; }
  .help { font: inherit; font-size: 0.85rem; padding: 6px 12px; border-radius: 8px;
    border: 1px solid var(--border); background: none; color: var(--ink); cursor: pointer; }

  .row.error .bubble { border-left-color: var(--error); }

  footer { flex-shrink: 0; padding: 14px 22px 20px; border-top: 1px solid var(--border); }
  form { display: flex; gap: 10px; align-items: flex-end; }
  textarea { flex: 1; resize: none; border: 1px solid var(--border); border-radius: 8px;
    background: var(--raised); color: var(--ink); font-family: "Karla", system-ui, sans-serif;
    font-size: 0.95rem; padding: 10px 13px; line-height: 1.4; max-height: 120px;
    field-sizing: content; }
  textarea::placeholder { color: var(--ink-muted); opacity: 1; }
  textarea:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
  button[type="submit"] { width: 42px; height: 42px; border-radius: 50%; border: none;
    background: var(--accent); color: var(--on-accent); font-size: 1.1rem; cursor: pointer;
    flex-shrink: 0; transition: background 0.15s ease; }
  button[type="submit"]:hover { background: var(--accent-deep); }
  button[type="submit"]:disabled { opacity: 0.5; cursor: default; }
  button[type="submit"]:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .hint { margin: 8px 2px 0; font-size: 0.72rem; color: var(--ink-muted); }

  @media (prefers-reduced-motion: reduce) { .thinking span, .cursor { animation: none; } }
</style>
<script>
  // Runs before the page is drawn, so a saved theme doesn't flash the other one.
  try {
    const saved = localStorage.getItem('alfred-theme');
    if (saved === 'dark' || saved === 'light') document.documentElement.dataset.theme = saved;
  } catch { /* storage is blocked; follow the device */ }
</script>
</head>
<body>
<div id="app">
  <header>
    <div class="wordmark"><h1>Alfred</h1><span class="tag">household</span></div>
    <div class="actions">
      <button class="help" id="help" type="button">What can you do?</button>
      <button class="help" id="theme" type="button"></button>
    </div>
  </header>
  <main id="thread" aria-live="polite"></main>
  <footer>
    <form id="composer">
      <textarea id="input" rows="1"
        placeholder="Ask, add or save something…"></textarea>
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

  const themeBtn = document.getElementById('theme');
  const deviceDark = matchMedia('(prefers-color-scheme: dark)');

  // Follows the device until someone picks a theme; the pick is kept on that device.
  function otherTheme() {
    const device = deviceDark.matches ? 'dark' : 'light';
    const current = document.documentElement.dataset.theme || device;
    return current === 'dark' ? 'light' : 'dark';
  }

  function labelThemeButton() {
    const next = otherTheme();
    themeBtn.textContent = next === 'dark' ? 'Dark' : 'Light';
    themeBtn.setAttribute('aria-label', 'Switch to ' + next + ' mode');
  }

  themeBtn.addEventListener('click', () => {
    const next = otherTheme();
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('alfred-theme', next); } catch { /* lasts until reload */ }
    labelThemeButton();
  });
  deviceDark.addEventListener('change', labelThemeButton);
  labelThemeButton();

  // Fills the box instead of sending, so an example can be edited first.
  function useExample(text) {
    input.value = text;
    input.focus();
  }

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  async function showIntro() {
    let topics;
    try {
      const resp = await fetch('/api/help');
      if (!resp.ok) return;
      topics = await resp.json();
    } catch { return; }  // the chat works without the intro
    if (!topics.length || thread.children.length) return;
    const intro = element('section', 'intro');
    const top = element('div');
    top.append(element('h2', '', 'What can I help with?'),
      element('p', '', 'Tap an example to edit it, or type in your own words.'));
    intro.append(top);
    for (const topic of topics) {
      const block = element('div');
      const chips = element('div', 'chips');
      for (const example of topic.examples) {
        const chip = element('button', 'chip', example);
        chip.type = 'button';
        chip.addEventListener('click', () => useExample(example));
        chips.append(chip);
      }
      block.append(element('h3', '', topic.title), element('p', '', topic.summary));
      if (topic.examples.length) block.append(chips);
      if (topic.not_yet) block.append(element('p', '', 'Not yet: ' + topic.not_yet + '.'));
      intro.append(block);
    }
    thread.append(intro);
  }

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
    const status = document.createElement('div');
    status.className = 'meta';
    row.appendChild(status);
    thread.scrollTop = thread.scrollHeight;
    return { row, bubble, status };
  }

  function revealInto(bubble, fullText, onDone) {
    bubble.classList.remove('thinking');
    bubble.innerHTML = '<span class="typed"></span><span class="cursor"></span>';
    const typed = bubble.querySelector('.typed');
    let i = 0;
    // Long replies take bigger steps, so the reveal stays around a second.
    const chunk = Math.max(1, Math.ceil(fullText.length / 70));
    const step = () => {
      if (i >= fullText.length) {
        bubble.querySelector('.cursor')?.remove();
        onDone?.();
        return;
      }
      typed.textContent += fullText.slice(i, i + chunk);
      i += chunk;
      thread.scrollTop = thread.scrollHeight;
      setTimeout(step, 10 + Math.random() * 14);
    };
    step();
  }

  // Yields the JSON payload of each server-sent event in a fetch response.
  async function* readEvents(resp) {
    const reader = resp.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    while (true) {
      const { value, done } = await reader.read();
      if (done) return;
      buffer += value;
      const frames = buffer.split('\\n\\n');
      buffer = frames.pop();
      for (const frame of frames) yield JSON.parse(frame.slice('data: '.length));
    }
  }

  let busy = false;

  function showError(row, bubble, status, text) {
    row.classList.add('error');
    bubble.classList.remove('thinking');
    bubble.textContent = text;
    status.textContent = 'alfred · ' + timeNow();
  }

  async function sendMessage(text) {
    addRow('user', text);
    const { row, bubble, status } = addThinking();
    busy = true;
    sendBtn.disabled = true;
    let finished = false;
    try {
      const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: sessionId, message: text }),
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      for await (const event of readEvents(resp)) {
        if (event.type === 'progress') {
          status.textContent = event.text;
        } else if (event.type === 'reply') {
          finished = true;
          status.textContent = '';
          revealInto(bubble, event.text, () => {
            status.textContent = 'alfred · ' + timeNow();
          });
        } else {
          finished = true;
          showError(row, bubble, status, event.text);
        }
      }
      if (!finished) throw new Error('connection closed');
    } catch (err) {
      if (!finished) {
        showError(row, bubble, status,
          'Lost the connection to Alfred (' + err.message + '). ' +
          'Your request may still have gone through, so check before sending it again.');
      }
    } finally {
      busy = false;
      sendBtn.disabled = false;
    }
  }

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text || busy) return;
    input.value = '';
    sendMessage(text);
  });

  document.getElementById('help').addEventListener('click', () => {
    if (!busy) sendMessage('What can you do?');
  });

  showIntro();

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
