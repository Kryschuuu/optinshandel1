"""Share the dashboard kill switch with a separately running paper bot."""

from __future__ import annotations

import json
from pathlib import Path

from app.risk_gate import KillSwitch
from app.utils import write_private_text

FILE_ACTOR = "kill_switch_file"


def write_kill_switch(path: str | Path, snapshot: dict) -> None:
    """Persist an active switch (mode 0600); remove the file after a reset."""
    target = Path(path)
    if not snapshot.get("active"):
        target.unlink(missing_ok=True)
        return
    write_private_text(target, json.dumps(snapshot))


def sync_kill_switch(path: str | Path, switch: KillSwitch) -> None:
    """Mirror the file onto ``switch``. An unreadable file counts as active."""
    target = Path(path)
    if target.exists():
        try:
            reason = str(json.loads(target.read_text(encoding="utf-8")).get("reason") or "")
        except (OSError, ValueError, AttributeError):
            reason = ""
        if not switch.active:
            switch.restore(reason or "Kill-switch file present", actor=FILE_ACTOR)
    elif switch.active and switch.snapshot()["actor"] == FILE_ACTOR:
        # Only lift what the file activated, never another activation.
        switch.reset(actor=FILE_ACTOR, confirmation="MANUAL_RESET")
