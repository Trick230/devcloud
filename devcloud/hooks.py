"""Claude Code hooks: devcloud's hooks/dc-hook.sh into ~/.claude/tools, and its entries into
~/.claude/settings.json (kept: every other setting and hook; an event that already runs
dc-hook.sh is left as it is)."""
from __future__ import annotations

import json
import os

from . import core

SRC = os.path.join(core.ROOT, "hooks", "dc-hook.sh")
EVENTS = (("SessionStart", "start", 90), ("UserPromptSubmit", "prompt", 15), ("Stop", "push", 10),
          ("SessionEnd", "end", 120), ("StopFailure", "limit", 20))


def install(update: bool = True) -> list[str]:
    """Returns what changed (nothing when all was in place); the replaced files keep a .bak.
    Without update, an existing hook is kept (dc claude pull syncs it, local edits included)."""
    claude = os.path.join(core.home(), ".claude")
    dst = os.path.join(claude, "tools", "dc-hook.sh")
    done = []
    new = core.read(SRC)
    try:
        old: bytes | None = core.read(dst)
    except OSError:
        old = None
    if old != new and (update or old is None):
        if old is not None:
            core.write(dst + ".bak", old)
        core.write(dst, new)
        if not core.WIN:
            os.chmod(dst, 0o755)
        done.append(dst)
    p = os.path.join(claude, "settings.json")
    try:
        text = core.read(p)
        s = json.loads(text)
    except OSError:
        text, s = None, {}
    except ValueError:
        s = None
    if not isinstance(s, dict) or not isinstance(s.get("hooks", {}), dict) \
            or not isinstance(s.get("env", {}), dict):
        raise core.Fail(f"{p} is not a valid settings file: fix it, then `dc hooks`")
    hooks = s.setdefault("hooks", {})
    added = []
    for event, action, timeout in EVENTS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise core.Fail(f"{p}: hooks.{event} is not a list: fix it, then `dc hooks`")
        if any("dc-hook.sh" in json.dumps(g) for g in groups):
            continue
        groups.append({"hooks": [{"type": "command", "command": f"bash ~/.claude/tools/dc-hook.sh {action}",
                                  "timeout": timeout}]})
        added.append(event)
    env = s.setdefault("env", {})
    here = core.ROOT.replace("\\", "/")
    default = os.path.normcase(os.path.join(core.home(), "devcloud"))
    if env.get("DEVCLOUD", here) != here or (os.path.normcase(core.ROOT) != default and "DEVCLOUD" not in env):
        env["DEVCLOUD"] = here   # where the hook finds dc
        added.append("DEVCLOUD")
    if not env:
        del s["env"]
    if added:
        if text is not None:
            core.write(p + ".bak", text)
        core.write(p, (json.dumps(s, indent=2) + "\n").encode())
        done.append(f"{p} ({', '.join(added)})")
    return done
