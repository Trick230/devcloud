"""Team instances: a state repo an organisation shares (<org>/devcloud-state, cloned into
.dc/teams/<org>/state) with its own age key, for the projects bound to it.

  init ORG      creates the private repo and the team's key (one member, once)
  join ORG      leaves a request (your personal public key) and prints its code
  add ORG LOGIN CODE  a member answers it: CODE, which the requester tells them themselves, proves
                the request is theirs; the team key goes into invites/<login>.age, encrypted to
                that key alone, and add prints the team key's code
  join ORG TEAMCODE  opens the invite, once TEAMCODE (from the member) proves the team's key
  join ORG KEYFILE|-  or with the key itself (a file, stdin, or DC_TEAM_KEY_<ORG>)
  token ORG     stores a GitHub token for the team's repos (stdin), when the usual one cannot
  bind ORG      ties the current project to the team: writes its .devcloud.json (commit it)
                and records the binding on this machine (each member runs it once)
  unbind ORG    the project is personal again on this machine
"""
from __future__ import annotations

import json
import os
import re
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


PUB_RE = re.compile(r"age1[02-9ac-hj-np-z]{58}")   # an age X25519 recipient
CODE_RE = re.compile(r"[a-z2-7]{4}(-[a-z2-7]{4}){3}")


def key_code(pub: str) -> str:
    """80 bits of the public key's sha256, read out between two people to prove a key is the one
    meant: a key made to match it would take about 2^80 tries."""
    import base64
    import hashlib
    c = base64.b32encode(hashlib.sha256(pub.strip().encode()).digest()).decode().lower()[:16]
    return "-".join(c[i:i + 4] for i in range(0, 16, 4))


def _norm(code: str) -> str:
    c = re.sub(r"[\s-]", "", code.lower())
    return "-".join(c[i:i + 4] for i in range(0, len(c), 4))


def _key_text(inst: core.Instance, source: str | None) -> str | None:
    """The team key given to join, or None: then an invite brings it."""
    if source:
        text = sys.stdin.read() if source == "-" else core.read(source).decode()
    elif os.environ.get(inst.key_env):
        text = os.environ[inst.key_env]
    else:
        return None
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
    head = core.git("ls-remote", "-q", url, "HEAD", check=False)
    if head.returncode == 0 and core.out(head):
        raise Fail(f"{inst.repo} exists already: `dc team join {org}` with a member's key")
    if head.returncode == 0:
        say(f"using the empty {inst.repo}")   # made on GitHub by hand: see below
    else:
        say(f"creating the private repo {inst.repo}")
    r = head if head.returncode == 0 else core.gh(
        "repo", "create", inst.repo, "--private", "--description", "devcloud team state", check=False)
    if r.returncode != 0:
        raise Fail(f"could not create {inst.repo} ({core.out(r) or (r.stderr or b'').decode().strip()[-200:]}): "
                   "a fine-grained token cannot create repos. Create it on GitHub (private, empty: "
                   f"https://github.com/new?owner={org}&name={inst.repo.split('/')[1]}&visibility=private) "
                   f"with a token that can, then `dc team init {org}` again. If it exists "
                   f"already, {token_help(inst)}, then `dc team init {org}` again")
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
    say(f"team {org} created. Each member runs `dc team join {org}` and tells you the code it "
        f"prints; you answer with `dc team add {org} LOGIN CODE`. The org's repos use the team by "
        "themselves")


def _pub(key_file: str) -> str:
    return core.out(core.run([core.tool("age-keygen"), "-y", key_file]))


def token_help(inst: core.Instance) -> str:
    from urllib.parse import urlencode
    q = urlencode({"name": f"devcloud {inst.team}", "target_name": inst.team, "expires_in": "90",
                   "description": f"devcloud: the {inst.team} team's repos", "contents": "write",
                   "actions": "write", "secrets": "write", "workflows": "write"})
    return (f"your GitHub token cannot reach {inst.repo}. Make one for the organisation "
            f"(choose its repositories: {inst.repo} and the team's projects): "
            f"https://github.com/settings/personal-access-tokens/new?{q} , then paste it into "
            f"`dc team token {inst.team}` (or ask an owner to give you access to {inst.repo})")


def _clone(inst: core.Instance) -> None:
    try:
        core.ensure_state()
    except Fail as e:
        raise Fail(f"{e}\n{token_help(inst)}") from None


def default_org(joined: bool) -> str:
    """The team meant when none is named: the current project's organisation, else the only
    team joined here (joined) or the only organisation of the GitHub account."""
    p = core.project()
    owner = (p.repo or "").partition("/")[0].lower() if p else ""
    teams = [i.team for i in core.joined()]
    if joined:
        if owner in teams:
            return owner
        if len(teams) == 1:
            return teams[0]
        raise Fail("name the team: " + (", ".join(teams) if teams else "this machine joined none"))
    try:
        me = core.whoami()
    except Fail:
        me = ""
    if owner and owner != me and core.ORG_RE.fullmatch(owner):
        return owner
    r = core.gh("api", "user/orgs", "--jq", ".[].login", check=False)
    orgs = [o.lower() for o in core.out(r).split()] if r.returncode == 0 else []
    if len(orgs) == 1:
        return orgs[0]
    raise Fail("name the organisation: `dc team join ORG`" + (f" ({', '.join(orgs)})" if orgs else ""))


def _ask(prompt: str) -> str | None:
    if not core.tty():
        return None
    try:
        return input(prompt).strip() or None
    except EOFError:
        return None


def _ask_code(prompt: str) -> str | None:
    """A code typed in (asked again while mistyped), or None."""
    while True:
        c = _ask(prompt)
        if c is None or CODE_RE.fullmatch(_norm(c)):
            return _norm(c) if c else None
        say("that is not a code (four groups of four letters and digits 2-7): try again")


WAIT = 30 * 60   # how long an interactive join waits for the invite


def _wait_invite(inst: core.Instance, me: str) -> bool:
    import time
    say("waiting for the invite (Ctrl+C stops; `dc team join` again later picks it up)")
    end = time.time() + WAIT
    while time.time() < end:
        time.sleep(10)
        r = core.gh("api", f"repos/{inst.repo}/contents/invites/{me}.age", "--silent", check=False)
        if r.returncode == 0:
            return True
    return False


def join(org: str | None = None, source: str | None = None) -> None:
    org = org or default_org(False)
    inst = core.Instance(core.check_org(org))
    team_code = None
    if source and source != "-" and not os.path.exists(source) and CODE_RE.fullmatch(_norm(source)):
        team_code, source = _norm(source), None
    key = _key_text(inst, source)
    _fresh(inst)
    invite = None
    try:
        core.use(inst)
        _clone(inst)
        if key is None:
            me = core.whoami()
            invite = os.path.join(inst.state, "invites", me + ".age")
            if not os.path.isfile(invite):
                _request(inst, me)
                _undo(inst)
                if core.tty():
                    if not _wait_invite(inst, me):
                        say(f"no invite yet: `dc team join {org}` again once a member has added you")
                        return
                    code = _ask_code("the team code the member gave you: ")
                    if code:
                        return join(org, code)
                    say(f"then `dc team join {org} TEAMCODE`")
                return
            if team_code is None:
                team_code = _ask_code("the team code the member who added you gave you: ")
            if team_code is None:
                raise Fail(f"an invite is waiting: `dc team join {org} CODE` with the team code the "
                           "member who added you told you")
            if key_code(core.only_recipient(core.recipient_keys())) != team_code:
                raise Fail(f"the team code does not match {inst.repo}'s key: someone else may have "
                           "changed it. Ask the member who added you to check `dc team add`'s code")
            personal = core.PERSONAL.key
            if not os.path.isfile(personal):
                raise Fail(f"no personal age key ({personal}) to open the invite: `dc setup` first")
            text = core.run([core.tool("age"), "-d", "-i", personal, invite]).stdout.decode()
            keys = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("AGE-SECRET-KEY-")]
            if len(keys) != 1:
                raise Fail(f"{invite} holds no age key")
            key = keys[0] + "\n"
        core.write(inst.key, key.encode(), private=True)
        core.ensure_key()       # the key must be the one recipients.txt names
        if os.path.isfile(os.path.join(inst.dir, "left")):
            os.remove(os.path.join(inst.dir, "left"))   # a member again
        if invite:
            os.remove(invite)   # opened: it served its purpose
            core.commit_state(f"team join {os.path.basename(invite)[:-4]}", ["invites"])
    except BaseException:
        _undo(inst)
        raise
    say(f"joined {org} ({inst.state}); its own repos now use the team by themselves. A project "
        f"of the team outside the organisation: `dc team bind {org}` in it")
    core.use(core.PERSONAL)
    moved = sorted(r for r in core.registry() if r.partition("/")[0].lower() == org)
    if moved:
        say(f"warning: {', '.join(moved)} used your personal state until now. From the next sync "
            "their Claude memory goes to the team, readable by every member: move private notes "
            "out of their memory folders first")


def _request(inst: core.Instance, me: str) -> None:
    """Leaves this machine's public key for a member to invite, and prints the code they check."""
    personal = core.PERSONAL.key
    if not os.path.isfile(personal):
        raise Fail(f"no personal age key ({personal}): `dc setup` first")
    pub = _pub(personal)
    core.write(os.path.join(inst.state, "requests", me + ".pub"), pub.encode() + b"\n")
    core.commit_state(f"team request {me}", ["requests"])
    say(f"asked to join {inst.team}. Your code: {key_code(pub)}\n    Tell it to a member yourself "
        f"(a call or a chat, not through GitHub); they run `dc team add` (or tell their Claude) and "
        f"give you the team code back. Then `dc team join {inst.team} TEAMCODE`")


def pending(state: str) -> list[str]:
    """The logins waiting for an invite (requests/<login>.pub)."""
    d = os.path.join(state, "requests")
    names = os.listdir(d) if os.path.isdir(d) else []
    return sorted(n[:-4] for n in names if n.endswith(".pub") and core.ORG_RE.fullmatch(n[:-4]))


def add(org: str | None, login: str | None, code: str | None) -> None:
    inst = _need_joined(org or default_org(True))
    org = inst.team
    core.use(inst)
    core.ensure_state()
    if not login:
        waiting = pending(inst.state)
        if len(waiting) != 1:
            raise Fail(f"dc team add {org} LOGIN CODE: " + (f"waiting: {', '.join(waiting)}" if waiting
                                                             else "nobody asked to join"))
        login = waiting[0]
    code = code or _ask_code(f"{login}'s code (they tell it to you themselves): ")
    if not code:
        raise Fail(f"dc team add {org} {login} CODE (the code `dc team join` printed for them)")
    login = core.check_org(login.strip())
    req = os.path.join(inst.state, "requests", login + ".pub")
    try:
        pub = core.read(req).decode().strip()
    except OSError:
        raise Fail(f"no request from {login}: they run `dc team join {org}` first") from None
    if not PUB_RE.fullmatch(pub):
        raise Fail(f"{req} holds no age public key")
    if key_code(pub) != _norm(code):
        raise Fail(f"the code does not match {login}'s request: someone else may have written it. "
                   f"Ask {login} for the code `dc team join {org}` printed, and run join again")
    sealed = core.run([core.tool("age"), "-r", pub], input=core.read(inst.key)).stdout
    team_pub = _pub(inst.key)   # this machine's key: recipients.txt may change in the push's pull
    core.write(os.path.join(inst.state, "invites", login + ".age"), sealed)
    os.remove(req)
    core.commit_state(f"team add {login}", ["invites", "requests"])
    say(f"invited {login}. Tell them yourself: `dc team join {org} {key_code(team_pub)}`")


def store_token(org: str | None) -> None:
    inst = core.Instance(core.check_org(org or default_org(False)))
    if core.tty():
        import getpass
        t = getpass.getpass(f"GitHub token for {inst.team} (hidden): ")
    else:
        t = sys.stdin.read()
    t = t.strip()
    if not re.fullmatch(r"(github_pat_|gh[pousr]_)[A-Za-z0-9_]{20,}", t):
        raise Fail("that is not a GitHub token")
    os.makedirs(inst.dir, exist_ok=True)
    core.restrict(inst.dir)
    core.write(inst.token, t.encode() + b"\n", private=True)
    say(f"token stored in {inst.token}; it is used for {inst.team}'s state and repos")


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
    prev = core.INSTANCE
    core.use(inst)
    try:
        core.lock_state()   # a hook's pull or push half-way would recreate what this removes
    finally:
        core.use(prev)
    for name in os.listdir(inst.dir):
        path = os.path.join(inst.dir, name)
        if path != inst.lock:   # held until exit: a waiting dc then finds the team left
            remove_tree(path) if os.path.isdir(path) else os.remove(path)
    core.write(os.path.join(inst.dir, "left"), b"")
    say(f"left {inst.team} on this machine. You still know its key: ask a member to run "
        f"`dc key rotate --team {inst.team}` and to remove your access to {inst.repo}")
