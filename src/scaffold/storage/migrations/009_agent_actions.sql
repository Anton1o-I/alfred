-- What an agent's tools did, one row per call. A row is written when the call
-- starts, so a call that never finished still shows. Holds message content
-- (arguments, summaries), which the regular logs leave out.
CREATE TABLE IF NOT EXISTS agent_actions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    agent           TEXT NOT NULL,
    request_id      TEXT NOT NULL DEFAULT '',
    conversation_id TEXT NOT NULL DEFAULT '',
    tool            TEXT NOT NULL,
    kind            TEXT NOT NULL,
    arguments       TEXT NOT NULL,
    status          TEXT NOT NULL,
    summary         TEXT NOT NULL DEFAULT '',
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    started_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_agent_actions_started ON agent_actions (started_at);
CREATE INDEX IF NOT EXISTS idx_agent_actions_conversation ON agent_actions (conversation_id);
