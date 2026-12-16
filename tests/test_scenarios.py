"""Replay the read-only directory scenarios against the shared synthetic vendor."""

import asyncio
from pathlib import Path
from statistics import median

from onsip_mcp.client import _parse_xml


def test_scenario_answers(gold_adapter):
    async def replay():
        async with gold_adapter({"package": "onsip_mcp"}) as app:
            start = 40
            pages = []
            while start < 47:
                result = await app.client.call_tool(
                    "list_call_detail_records",
                    {"start_cdr_id": start, "end_cdr_id": 47, "limit": 2},
                )
                assert not result.is_error
                page = result.structured_content
                pages.append(page)
                if not page["truncated"]:
                    break
                assert page["next_start_cdr_id"] > start
                start = page["next_start_cdr_id"]
            records = [row for page in pages for row in page["records"]]
            ids = [int(row["CdrId"]) for row in records]
            durations = {int(r["CdrId"]): int(r["Duration"]) for r in records if "Duration" in r}

            assert not app.mutations
            return [
                len(set(ids)),
                ",".join(str(i) for i in range(40, 47) if i not in ids),
                max(durations, key=durations.__getitem__),
                sum(durations.values()),
                len(ids) - len(durations),
                next(i for i, v in durations.items() if v == 0),
                pages[0]["next_start_cdr_id"],
                ids[-1],
                len(pages),
                median(v for v in durations.values() if v > 0),
            ]

    path = Path(__file__).resolve().parents[1] / "evals/scenarios.xml"
    cases = _parse_xml(path.read_bytes())
    answers = [case.findtext("answer") for case in cases]
    assert len({case.findtext("question") for case in cases}) == 10
    assert [str(value) for value in asyncio.run(replay())] == answers
