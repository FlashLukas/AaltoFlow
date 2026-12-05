"""Start the AaltoFlow MCP server: the lab's scan server as tools for an AI assistant.

You do not normally start this yourself: Claude Desktop or Claude Code starts
it (over stdin/stdout) when Mission Control > "AI access..." has added it to
their configuration. By hand, to see that it starts:

    python scripts/run_mcp.py          # then type nothing; Ctrl+C ends it

What the assistant may do (off / read / propose / run) is set in Mission
Control and read again at every tool call. What it does and why:
scan_core/mcp_server.py and docs/DEVELOPER_NOTES.md, "AI access (MCP)".
"""

from __future__ import annotations

import sys
from pathlib import Path

# run straight from a checkout: scan-core's root holds the scan_core package
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scan_core.mcp_server import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
