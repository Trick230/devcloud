"""Team instances: a state repo an organisation shares (<org>/devcloud-state, cloned into
.dc/teams/<org>/state) with its own age key, for the projects bound to it.

  init ORG      creates the private repo and the team's key (one member, once)
  join ORG      clones it here with the key a member gave you (stdin, a file or DC_TEAM_KEY_<ORG>)
  bind ORG      ties the current project to the team: writes its .devcloud.json (commit it)
                and records the binding on this machine (each member runs it once)
  unbind ORG    the project is personal again on this machine
"""
from __future__ import annotations

import json
import os
import shutil
import sys

from . import core
from .core import Fail, say

TEAM_README = b"""# devcloud-state (team)

Shared state of a devcloud team: `secrets/` (age-encrypted .env files of the team's
projects, and `_global` with the team's Drive remote), `drive/` (manifests), `claude/`
(the projects' memory and agent files), `sessions/` (who works where). Encrypted to the team's
own key, which only its members hold. Written by `dc`; do not edit by hand.
"""


def remove_tree(path: str) -> None:
    """rmtree that also takes git's read-only objects (Windows refuses to delete those)."""
    import stat

    def retry(func, p, _exc):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if os.path.isdir(path):
        shutil.rmtree(path, onexc=retry) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=retry)


def _key_text(inst: core.Instance, source: str | None) -> str:
    if source:
        text = sys.stdin.read() if source == "-" else core.read(source).decode()
    elif os.environ.get(inst.key_env):
        text = os.environ[inst.key_env]
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        raise Fail(f"dc team join {inst.team} KEYFILE (or - for stdin, or set {inst.key_env}): "
                   "the key a member printed with `dc key --team "
                   f"{inst.team}`")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not any(ln.startswith("AGE-SECRET-KEY-") for ln in lines):
        raise Fail("no AGE-SECRET-KEY- line in the key given")
    return "\n".join(lines) + "\n"


def _undo(inst: core.Instance) -> None:
    """Removes what a failed init or join made here: the clone and the key, never a gh-token or
    bindings the user put in the folder first."""
    remove_tree(inst.state)
    if os.path.isfile(inst.key):
        os.remove(inst.key)
    try:
        os.rmdir(inst.dir)   # only when nothing else is left in it
    except OSError:
        pass


def _fresh(inst: core.Instance) -> None:
    if os.path.isdir(inst.state):
        raise Fail(f"this machine already joined {inst.team} ({inst.state})")
    if core.EPHEMERAL:
        raise Fail("join a team on a lasting machine (a web session gets the key in "
                   f"{inst.key_env})")
    os.makedirs(inst.dir, exist_ok=True)
    core.restrict(inst.dir)


def init(org: str) -> None:
    inst = core.Instance(core.check_org(org))
    _fresh(inst)
    core.use(inst)
    core.lock_state()
    url = f"{core.GH}/{inst.repo}.git"
    if core.git("ls-remote", "-q", url, "HEAD", check=False).returncode == 0:
        raise Fail(f"{inst.repo} exists already: `dc team join {org}` with a member's key")
    say(f"creating the private repo {inst.repo}")
    core.gh("repo", "create", inst.repo, "--private", "--description", "devcloud team state")
    try:
        core.git("clone", "-q", url, inst.state)
        core.run([core.tool("age-keygen"), "-o", inst.key])
        core.restrict(inst.key)
        if not core.WIN:
            os.chmod(inst.key, 0o600)
        pub = core.out(core.run([core.tool("age-keygen"), "-y", inst.key]))
        core.write(core.recipients(), pub.encode() + b"\n")
        core.write(os.path.join(inst.state, "README.md"), TEAM_README)
        core.git("checkout", "-q", "-B", "main", cwd=inst.state)
        core.commit_state("team init", ["README.md", "recipients.txt"])
    except BaseException:
        _undo(inst)
        say(f"team init failed: {inst.repo} was created but holds nothing; delete it on GitHub "
            "before running init again")
        raise
    say(f"team {org}: key in {inst.key}. Give it to each member over a private channel "
        f"(`dc key --team {org}` prints it); they run `dc team join {org}`. Then `dc team bind "
        f"{org}` in each project the team shares")


def join(org: str, source: str | None = None) -> None:
    inst = core.Instance(core.check_org(org))
    key = _key_text(inst, source)
    _fresh(inst)
    try:
        core.write(inst.key, key.encode(), private=True)
        core.use(inst)
        core.ensure_state()
        core.ensure_key()       # the key must be the one recipients.txt names
    except BaseException:
        _undo(inst)
        raise
    say(f"joined {org} ({inst.state}); `dc team bind {org}` in each project of the team")


def _need_joined(org: str) -> core.Instance:
    inst = core.Instance(core.check_org(org))
    if inst.team not in [i.team for i in core.joined()]:
        raise Fail(f"this machine has not joined {org} (`dc team join {org}`)")
    return inst


def bind(p: core.Project, org: str) -> bool:
    """Ties p to the team here; True when it wrote a new .devcloud.json (to commit)."""
    inst = _need_joined(org)
    if not p.repo:
        raise Fail(f"{p.name} has no GitHub origin to bind")
    org = inst.team
    if p.repo.partition("/")[0].lower() == org:   # the org's own repo follows the team by itself
        inst.bind(p.repo, p.root)
        return False
    declared = core.declared_team(p.root)
    if declared not in (None, org):
        raise Fail(f"{p.name}'s {core.PROJECT_FILE} names the team {declared}")
    for other in core.joined():
        if other.team != org and p.repo.lower() in other.bound():
            raise Fail(f"{p.name} is bound to {other.team} here (`dc team unbind {other.team}`)")
    if declared is None:
        text = json.dumps({"state": inst.repo}, indent=1) + "\n"
        core.write(os.path.join(p.root, core.PROJECT_FILE), text.encode())
    inst.bind(p.repo, p.root)
    return declared is None


def unbind(p: core.Project, org: str) -> None:
    _need_joined(org).bind(p.repo or "", on=False)


def active(state: str, now: float) -> list[str]:
    """Who is working on the team's projects: one line per live claim (sessions/<proj>/<login>.json)."""
    from devcloud import session
    lines = []
    root = os.path.join(state, "sessions")
    for proj in sorted(os.listdir(root)) if os.path.isdir(root) else []:
        folder = os.path.join(root, proj)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            c = session._load(os.path.join(folder, name)) if name.endswith(".json") else None
            line = session.claim_line(name[:-5], c, now)
            if line and session._FIELD.fullmatch(proj):
                lines.append(f"{proj}: {line}")
    return lines


def who(org: str) -> list[str]:
    inst = _need_joined(org)
    core.use(inst)
    core.ensure_state()
    import time
    return active(inst.state, time.time()) or [f"nobody is working on {inst.team}'s projects"]


def leave(org: str) -> None:
    """Removes the team from this machine (its state clone, key, token, bindings, merge bases).
    The key it held still opens what the team stored: the others should rotate it."""
    inst = _need_joined(org)
    others = [r for r in inst.bound() if r.partition("/")[0] != inst.team]   # the org's own follow it
    if others:
        raise Fail(f"{', '.join(others)} still bound to {inst.team} here: `dc team unbind "
                   f"{inst.team}` in each (and remove its {core.PROJECT_FILE}) first")
    remove_tree(inst.dir)
    say(f"left {inst.team} on this machine. You still know its key: ask a member to run "
        f"`dc key rotate --team {inst.team}` and to remove your access to {inst.repo}")
