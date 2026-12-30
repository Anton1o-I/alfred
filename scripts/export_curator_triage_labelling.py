"""Export historical curator.triage spans from Phoenix for offline labelling.

Part 1 of the curator-triage-decision-model experiment
(docs/curator-triage-decision-model.md). Pulls every `curator.triage` LLM
span for the configured date windows, recovers the per-item text (title,
source, authors, authorship signals, summary) and the old LLM's decision
from each span's child `agent run` span (`pydantic_ai.all_messages` /
`final_result` attributes — the triage span itself carries token counts
only, no content), and writes:

  - <out-dir>/export_raw.jsonl   full record incl. the old model's score,
                                  for later evaluation. NOT for labelling.
  - <out-dir>/labelling.csv       same items, old scores hidden, with
                                  empty label/topic/notes columns for the
                                  user to fill in by hand.

All runs in the test/tuning windows used prompt `curator.triage@1.2`,
the single-item-per-call format (batching was introduced after the last
exported run) — one triage span = one item, no batch-splitting needed.

Usage:
    uv run python scripts/export_curator_triage_labelling.py

Both outputs are git-ignored (data/curator_eval/) per the experiment doc.
"""

from __future__ import annotations

import csv
import json
import random
import re
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

PHOENIX_BASE_URL = "http://localhost:6006"
PROJECT = "alfred"

# Complete weekly runs to use as the held-out test set — see
# docs/curator-triage-decision-model.md. The main eval metric needs
# complete runs, not a random sample across runs.
TEST_DATES: set[date] = {
    date(2026, 11, 30),
    date(2026, 12, 7),
    date(2026, 12, 14),
}

# Pool of earlier dates to sample the tuning set from (anything before the
# test window). Excluding test dates is automatic since they're all later.
TUNING_SAMPLE_SIZE = 40
TUNING_SEED = 1317  # fixed so re-running reproduces the same tuning sample

OUT_DIR = Path("data/curator_eval")

_ITEM_RE = re.compile(
    r"Title: (?P<title>.*?)\n"
    r"Source: (?P<source>.*?)\n"
    r"Source's topic hints: (?P<topic_hints>.*?)\n"
    r"Authors: (?P<authors>.*?)\n"
    r"AUTHORSHIP SIGNAL — matched top-tier authors: (?P<matched_authors>.*?)\n"
    r"AUTHORSHIP SIGNAL — matched top-tier labs in abstract: (?P<matched_labs>.*?)\n"
    r"Summary/abstract: (?P<summary>.*?)\n\n"
    r"Classify into a topic_id",
    re.DOTALL,
)


@dataclass
class TriageRecord:
    item_id: str  # triage span_id — stable join key between the two outputs
    run_date: str  # ISO date, derived from the triage span's start_time
    split: str  # "test" | "tuning"
    title: str
    source_name: str
    topic_hints: str
    authors: str
    matched_authors: str
    matched_labs: str
    summary: str
    old_topic_id: str | None
    old_relevance: float | None
    old_rationale: str | None


def _get_spans(client: httpx.Client, **params: object) -> list[dict]:
    """GET /v1/projects/{project}/spans, following cursor pagination."""
    out: list[dict] = []
    cursor: str | None = None
    while True:
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        resp = client.get(
            f"{PHOENIX_BASE_URL}/v1/projects/{PROJECT}/spans",
            params=q,
            timeout=30,
        )
        resp.raise_for_status()
        body = resp.json()
        out.extend(body["data"])
        cursor = body.get("next_cursor")
        if not cursor:
            return out


def _extract_item_fields(user_message_text: str) -> dict[str, str] | None:
    m = _ITEM_RE.search(user_message_text)
    if not m:
        return None
    return {k: v.strip() for k, v in m.groupdict().items()}


def _parse_agent_run(agent_run_span: dict) -> tuple[dict[str, str] | None, dict | None]:
    """Return (item_fields, old_decision) parsed out of the agent-run span."""
    attrs = agent_run_span.get("attributes", {})
    messages_raw = attrs.get("pydantic_ai.all_messages")
    if not messages_raw:
        return None, None
    try:
        messages = json.loads(messages_raw)
    except json.JSONDecodeError:
        return None, None

    user_text = None
    for msg in messages:
        if msg.get("role") == "user":
            for part in msg.get("parts", []):
                if part.get("type") == "text" and "CONTENT TO TRIAGE" in (
                    part.get("content") or ""
                ):
                    user_text = part["content"]
                    break
        if user_text:
            break
    item_fields = _extract_item_fields(user_text) if user_text else None

    old_decision = None
    final_result_raw = attrs.get("final_result")
    if final_result_raw:
        try:
            old_decision = json.loads(final_result_raw)
        except json.JSONDecodeError:
            old_decision = None

    return item_fields, old_decision


def export() -> list[TriageRecord]:
    records: list[TriageRecord] = []
    with httpx.Client() as client:
        triage_spans = _get_spans(client, name="curator.triage", limit=1000)
        print(f"Found {len(triage_spans)} curator.triage spans total.")

        # Bucket by run_date so we can pick the tuning sample from
        # everything outside the test window.
        by_date: dict[date, list[dict]] = {}
        for span in triage_spans:
            run_date = datetime.fromisoformat(span["start_time"]).astimezone(UTC).date()
            by_date.setdefault(run_date, []).append(span)

        test_spans = [s for d in TEST_DATES for s in by_date.get(d, [])]
        print(f"Test set: {len(test_spans)} items across {sorted(TEST_DATES)}.")

        tuning_pool = [s for d, spans in by_date.items() if d not in TEST_DATES for s in spans]
        rng = random.Random(TUNING_SEED)
        tuning_spans = rng.sample(tuning_pool, k=min(TUNING_SAMPLE_SIZE, len(tuning_pool)))
        print(
            f"Tuning set: {len(tuning_spans)} items sampled from {len(tuning_pool)} earlier items."
        )

        for split, spans in (("test", test_spans), ("tuning", tuning_spans)):
            for span in spans:
                span_id = span["context"]["span_id"]
                run_date = datetime.fromisoformat(span["start_time"]).astimezone(UTC).date()
                children = _get_spans(client, parent_id=span_id)
                agent_run = next((c for c in children if c["name"] == "agent run"), None)
                if agent_run is None:
                    print(f"  skip {span_id}: no agent run child span found")
                    continue
                item_fields, old_decision = _parse_agent_run(agent_run)
                if item_fields is None:
                    print(f"  skip {span_id}: could not parse item text from agent run span")
                    continue
                records.append(
                    TriageRecord(
                        item_id=span_id,
                        run_date=run_date.isoformat(),
                        split=split,
                        title=item_fields["title"],
                        source_name=item_fields["source"],
                        topic_hints=item_fields["topic_hints"],
                        authors=item_fields["authors"],
                        matched_authors=item_fields["matched_authors"],
                        matched_labs=item_fields["matched_labs"],
                        summary=item_fields["summary"],
                        old_topic_id=(old_decision or {}).get("topic_id"),
                        old_relevance=(old_decision or {}).get("relevance"),
                        old_rationale=(old_decision or {}).get("rationale"),
                    )
                )
    return records


def write_outputs(records: list[TriageRecord]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    raw_path = OUT_DIR / "export_raw.jsonl"
    with open(raw_path, "w") as f:
        for r in records:
            f.write(json.dumps(asdict(r)) + "\n")
    print(f"Wrote {len(records)} records to {raw_path}")

    labelling_path = OUT_DIR / "labelling.csv"
    fieldnames = [
        "item_id",
        "run_date",
        "split",
        "title",
        "source_name",
        "authors",
        "summary",
        "label",  # user fills in: keep | maybe | skip
        "topic",  # user fills in: one of the topic_ids, or none
        "notes",  # optional free text
    ]
    with open(labelling_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow(
                {
                    "item_id": r.item_id,
                    "run_date": r.run_date,
                    "split": r.split,
                    "title": r.title,
                    "source_name": r.source_name,
                    "authors": r.authors,
                    "summary": r.summary,
                    "label": "",
                    "topic": "",
                    "notes": "",
                }
            )
    print(f"Wrote {len(records)} rows to {labelling_path} (old scores hidden)")


if __name__ == "__main__":
    write_outputs(export())
