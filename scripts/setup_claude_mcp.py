"""One-shot setup: register OnboardBuddy AI as an MCP server in Claude Desktop.

Usage:
    python scripts/setup_claude_mcp.py            # stdio mode (recommended)
    python scripts/setup_claude_mcp.py --http     # streamable HTTP mode
    python scripts/setup_claude_mcp.py --remove   # remove the entry again

Writes/merges `onboardbuddy` into Claude Desktop's claude_desktop_config.json
(%APPDATA%\\Claude on Windows, ~/Library/Application Support/Claude on macOS,
~/.config/Claude on Linux). Idempotent — safe to run multiple times.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVER_KEY = "onboardbuddy"


def config_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return base / "Claude" / "claude_desktop_config.json"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    return Path.home() / ".config" / "Claude" / "claude_desktop_config.json"


def build_entry(use_http: bool) -> dict:
    env = {
        "PYTHONPATH": str(PROJECT_ROOT),
        # Do NOT set ONBOARDING_DB_PATH here — leaving it unset keeps the MCP
        # server on the same MongoDB backend as the web app (DB_BACKEND=mongodb).
    }
    if use_http:
        # Streamable HTTP mode: Claude connects to the running server.
        return {"url": f"http://127.0.0.1:{os.getenv('MCP_PORT', '8001')}/mcp"}
    return {
        "command": sys.executable,
        "args": ["-m", "backend.mcp_server", "--stdio"],
        "env": env,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure OnboardBuddy MCP in Claude Desktop.")
    parser.add_argument("--http", action="store_true", help="Use streamable HTTP instead of stdio.")
    parser.add_argument("--remove", action="store_true", help="Remove the onboardbuddy entry.")
    args = parser.parse_args()

    path = config_path()
    if args.remove:
        if not path.exists():
            print(f"No config found at {path}; nothing to remove.")
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers", {})
        if SERVER_KEY not in servers:
            print(f"'{SERVER_KEY}' not present in {path}.")
            return 0
        del servers[SERVER_KEY]
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        print(f"Removed '{SERVER_KEY}' from {path}. Restart Claude Desktop.")
        return 0

    data: dict = {"mcpServers": {}}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print(f"Warning: {path} is not valid JSON — backing it up before overwrite.")
            backup = path.with_suffix(".json.bak")
            backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            data = {}
    data.setdefault("mcpServers", {})
    data["mcpServers"][SERVER_KEY] = build_entry(args.http)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    mode = "streamable HTTP (start server first: python -m backend.mcp_server)" if args.http else "stdio (auto-starts with Claude)"
    print(f"Added '{SERVER_KEY}' MCP server to {path}")
    print(f"Mode: {mode}")
    print("Restart Claude Desktop, then try: 'Show all interns overview'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
