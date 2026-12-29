"""Compare MCP discovery size and the same two read-only calls in fresh processes."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


async def probe():
    sys.path.insert(0, str(ROOT / "pc"))
    from reconbridge_mcp.server import mcp
    tools = await mcp.list_tools()
    description = [t.model_dump(mode="json", exclude_none=True) for t in tools]
    size = len(json.dumps(description, ensure_ascii=False).encode())
    sample = ROOT / "pc/samples/studio"
    before, after = (json.loads((sample / n).read_bytes()) for n in ("complete.json", "gap.json"))
    manager = mcp._tool_manager
    inventory = await manager.call_tool("capability_inventory", {})
    result = await manager.call_tool("compare_reports", {"before": before, "after": after})
    passed = int(len(inventory["loaded"]) == len(tools)) + int(result["median_delta"] == {"cold_start_ms": 10})
    return dict(mode=inventory["profile"], tools=len(tools), schema_bytes=size, calls=2, passed=passed)


if __name__ == "__main__":
    if "--probe" in sys.argv:
        print(json.dumps(asyncio.run(probe())))
    else:
        for mode in ("lite", "standard", "full"):
            subprocess.run([sys.executable, __file__, "--probe"], check=True,
                           env=dict(os.environ, RECONBRIDGE_PROFILE=mode))

