"""Additional coverage for the worked read, tool effects and workflow alias."""

import asyncio
import json
import re
from pathlib import Path

from tests.offline import EXAMPLE, READ, SAMPLES


def test_worked_read_and_discovery(gold_adapter):
    async def check():
        async with gold_adapter({"package": "onsip_mcp"}) as app:
            tools = (await app.client.list_tools()).tools
            reads = set()
            assert {tool.name for tool in tools} == app.metadata.keys()
            assert all(tool.title and len(tool.name) <= 64 for tool in tools)
            writes = {"initiate_click_to_call": (False, True, False, True)}
            for tool in tools:
                hints = tool.annotations
                assert hints is not None
                if hints.read_only_hint:
                    reads.add(tool.name)
                assert (
                    hints.read_only_hint,
                    hints.destructive_hint,
                    hints.idempotent_hint,
                    hints.open_world_hint,
                ) == writes.get(tool.name, (True, False, True, True))
                assert ("confirm" in tool.input_schema["properties"]) == (tool.name in writes)
            assert reads == SAMPLES.keys()
            assert len(app.server.instructions.encode()) <= 4096
            example = await app.client.call_tool(READ, SAMPLES[READ])
            assert not example.is_error
            assert {k: example.structured_content[k] for k in EXAMPLE} == EXAMPLE
            md = (Path(__file__).resolve().parents[1] / "README.md").read_text()
            for group in ("tools", "prompts", "resources"):
                section = md.split(f"<!-- {group}:start -->")[1].split(f"<!-- {group}:end -->")[0]
                names = re.findall(r"^\| \x60([^\x60]+)\x60 \|", section, re.M)
                listing = await getattr(app.server, "list_" + group)()
                expected = [str(row.uri) if group == "resources" else row.name for row in listing]
                assert sorted(names) == sorted(expected)
            args = ", ".join(f"{key}={json.dumps(val)}" for key, val in SAMPLES[READ].items())
            assert f"{READ}({args})" in md
            match = re.search(r"```json\n(.*?)\n```", md, re.S)
            assert match is not None
            assert json.loads(match[1]) == EXAMPLE
            guide = await app.client.read_resource("onsip://guide/workflows")
            alias = await app.client.read_resource("onsip://reference/workflows")
            assert guide.contents[0].text == alias.contents[0].text
            assert guide.contents[0].mime_type == alias.contents[0].mime_type == "text/markdown"
            assert not app.mutations

    asyncio.run(check())
