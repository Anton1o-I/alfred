"""`alfred meals-mcp` as another app runs it: separate process, other folder."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

REPO = Path(__file__).resolve().parents[3]


async def test_tools_work_over_stdio(tmp_path: Path) -> None:
    project, elsewhere = tmp_path / "project", tmp_path / "elsewhere"
    elsewhere.mkdir()
    (project / "config").mkdir(parents=True)
    for name in ("settings.yaml", "agents.yaml", "notifications.yaml", "meals.yaml"):
        shutil.copy(REPO / "config" / name, project / "config" / name)

    transport = StdioTransport(
        sys.executable,
        ["-m", "cli.main", "meals-mcp", "--config-dir", str(project / "config")],
        env={"PYTHONPATH": str(REPO), "LITELLM_MASTER_KEY": "unused"},
        cwd=str(elsewhere),
    )
    async with Client(transport) as client:
        assert "get_shopping_list" in {t.name for t in await client.list_tools()}
        added = await client.call_tool("add_items", {"items": [{"item": "milk"}]})
    assert added.structured_content["result"][0]["text"] == "milk"
    assert (project / "data" / "alfred.db").exists()
    assert not list(elsewhere.iterdir())
