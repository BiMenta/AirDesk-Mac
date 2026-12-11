from __future__ import annotations

"""Optional Claude Code hook helper for instant AirDesk Dynamic Island updates.

Reads hook JSON from stdin and posts a lightweight status event to AirDesk.
Never fails or blocks Claude Code if AirDesk is not running.
"""

import json
import os
import sys
import urllib.request

PORT = os.getenv("AIRDESK_PORT", "18720")
URL = f"http://127.0.0.1:{PORT}/api/ai-event"

EVENT_MAP = {
    "UserPromptSubmit": ("thinking", "正在理解你的需求", False),
    "PreToolUse": ("working", "正在执行工具操作", False),
    "PostToolUse": ("thinking", "正在整理执行结果", False),
    "Notification": ("waiting_user", "等待你的确认或输入", True),
    "Stop": ("completed", "当前任务已完成", True),
}


def main() -> None:
    try:
        raw = sys.stdin.read().strip()
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {}

    hook_event = str(data.get("hook_event_name") or (sys.argv[1] if len(sys.argv) > 1 else "PreToolUse"))
    status, default_summary, needs_attention = EVENT_MAP.get(hook_event, ("working", "处理中", False))
    tool_name = data.get("tool_name")
    summary = f"调用 {tool_name}" if hook_event == "PreToolUse" and tool_name else (data.get("message") or default_summary)
    session_id = str(data.get("session_id") or "default")

    payload = json.dumps(
        {
            "id": f"claude-hook:{session_id}",
            "provider": "claude",
            "label": "Claude Code",
            "status": status,
            "summary": str(summary)[:120],
            "needsAttention": needs_attention,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.6):
            pass
    except Exception:
        pass


if __name__ == "__main__":
    main()
