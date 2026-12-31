"""The n8n workflow files must match the jobs in config/settings.yaml."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from apscheduler.triggers.cron import CronTrigger

ROOT = Path(__file__).resolve().parents[2]
_DAY_NUMBERS = {"sun": "0", "mon": "1"}  # n8n counts days from Sunday
MODE_ROUTINES = {"briefing"}


def _jobs_in_settings() -> set[tuple[str, str, str | None]]:
    tasks = yaml.safe_load((ROOT / "config/settings.yaml").read_text())["scheduled_tasks"]
    jobs = set()
    for task in tasks:
        if not task["enabled"]:
            continue
        CronTrigger.from_crontab(task["cron"])  # raises on a bad expression
        *rest, day = task["cron"].split()
        cron = " ".join([*rest, _DAY_NUMBERS.get(day, day)])
        mode = task["message"] if task["agent_name"] in MODE_ROUTINES else None
        jobs.add((cron, task["agent_name"], mode))
    return jobs


def _job(workflow: dict[str, Any]) -> tuple[str, str, str | None]:
    trigger, post = workflow["nodes"]
    body = json.loads(post["parameters"].get("jsonBody", "{}"))
    cron = trigger["parameters"]["rule"]["interval"][0]["expression"]
    return cron, post["parameters"]["url"].rsplit("/", 1)[-1], body.get("mode")


WORKFLOWS = {p.stem: json.loads(p.read_text()) for p in (ROOT / "n8n/workflows").glob("*.json")}


def test_there_is_one_workflow_per_job() -> None:
    assert len(WORKFLOWS) == len({_job(w) for w in WORKFLOWS.values()})
    # Jobs leave settings.yaml one at a time as they move over to n8n.
    assert _jobs_in_settings() <= {_job(w) for w in WORKFLOWS.values()}


@pytest.mark.parametrize("name", sorted(WORKFLOWS))
def test_workflow_file_is_safe_to_import(name: str) -> None:
    workflow = WORKFLOWS[name]
    trigger, post = workflow["nodes"]
    assert workflow["name"] == name
    assert workflow["active"] is False  # importing must never start a second copy
    assert workflow["connections"][trigger["name"]]["main"][0][0]["node"] == post["name"]
    assert post["credentials"]["httpHeaderAuth"]["id"] == "REPLACE_WITH_CREDENTIAL_ID"
