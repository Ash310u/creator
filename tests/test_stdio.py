"""Start the real server over stdio, as Claude Code does, and call tools through MCP."""

import sys

import anyio
import pytest

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

EXPECTED = {"setup_check", "project_open", "analyze", "transcript", "search", "frames", "list_options",
            "get_recipe", "edit", "history", "render", "get_job", "review", "project_status", "style",
            "build_from_script"}


@pytest.mark.slow
def test_server_over_stdio(workdir):
    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-m", "videotoolkit.server"], cwd=str(workdir))
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert EXPECTED <= tools

            opened = await session.call_tool("project_open", {"media": ["raw/take1.mp4"]})
            text = opened.content[0].text
            assert "Created project" in text
            project = str(workdir / "raw" / "take1_edit")

            edited = await session.call_tool("edit", {
                "project": project, "based_on_version": 1,
                "changes": [{"action": "add", "op": "remove_silence", "params": {"preset": "tight", "threshold_db": -40}}],
            })
            assert "Saved version 2" in edited.content[0].text, edited.content[0].text

            sheet = await session.call_tool("frames", {"project": project})
            assert [c.type for c in sheet.content] == ["text", "image"]

            reviewed = await session.call_tool("review", {"project": project, "encoder": "cpu"})
            assert [c.type for c in reviewed.content] == ["text", "image"], reviewed.content[0].text
            assert "Version 2" in reviewed.content[0].text

            bad = await session.call_tool("edit", {"project": project, "based_on_version": 1,
                                                   "changes": [{"action": "remove", "step_id": "s1"}]})
            assert bad.is_error and "latest is 2" in bad.content[0].text

    anyio.run(main)
