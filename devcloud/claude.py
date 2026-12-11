"""The agent setup that makes Claude Code work, in the state repo under claude/:

  global/claude/  ~/.claude: CLAUDE.md, agents/, tools/ (scripts), themes/, keybindings.json,
                  statusline-command.sh
  os/<os>/        settings that hold this OS's paths: ~/.claude/settings.json
  memory/<proj>/  ~/.claude/projects/<slug of the project path>/memory/ (the slug differs per
                  machine, the project name does not)
  projects/<proj>/ the project's agent files and private docs that git does not track
                  (CLAUDE.md, CLAUDE.local.md, .claude/, .agents/, internal/)

devcloud's own clone is the project "devcloud" here (self_project), so its memory and agent
files follow the user between machines too; everywhere else (secrets, runs, sessions) it is no project.

Never credentials (.credentials.json), sessions, history or caches. Each file is
merged three-way against what this machine last synced (.dc/sync.json): a side that did not
change takes the other; a file changed on both sides keeps the local copy and writes the
stored one next to it as <name>.dc-remote (on an ephemeral machine, a file it never synced
takes the stored copy). Merge what you need from the .dc-remote copy into the file, delete the
.dc-remote copy, and the next push stores your version. In the personal state a deletion
propagates (not when more than 5 at once) when the file was in sync at its recorded place (sync.json
<rel>#path) and its folder is still there; in a team's state deleted files are not propagated.
Files that run code (settings.json, tools, hooks) are applied only when a machine holding the
age key stored them (state signed.json): a GitHub token alone cannot plant a hook.

A project bound to a team (core.instance_for) syncs into the team's state instead: its memory
and its untracked CLAUDE.md, .claude/, .agents/ and internal/, never ~/.claude,
CLAUDE.local.md, settings.local.json or MEMORY.md. Every member holds the team key, so a
member can store code (hooks, agents, tools, settings) that runs on the others' machines: a
team trusts its members like their commits. Team code needs the team key's signature, not a
PC's, and every pull lists the code it applied.
"""
from __future__ import annotations

import os
import re
import subprocess
from functools import lru_cache

from . import core
from .core import say

GLOBAL = {   # state prefix: (home subdir, files, dirs (recursive), file patterns in dirs)
    "global/claude": (".claude", ["CLAUDE.md", "keybindings.json", "statusline-command.sh"],
                      ["agents", "tools", "themes"]),
}
PER_OS = {"claude": (".claude", ["settings.json"])}
PROJECT_FILES = ["CLAUDE.md", "CLAUDE.local.md"]
PROJECT_DIRS = [".claude", ".agents", "internal"]
TEAM_PROJECT_FILES = ["CLAUDE.md"]
SKIP = re.compile(r"(^|/)(__pycache__|node_modules)(/|$)|\.pyc$|(^|/)settings\.local\.json$"
                  r"|\.dc-remote(-2)?$|(^|/)\.credentials\.json$")


def slug(path: str) -> str:
    """Claude Code's folder name for a project path."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.normpath(path))


def _walk(base: str, rel_dir: str) -> list[str]:
    top = os.path.join(base, rel_dir)
    res = []
    for d, dirs, files in os.walk(top):
        dirs[:] = [x for x in dirs if x not in ("__pycache__", "node_modules", ".git")]
        for f in files:
            res.append(os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/"))
    return res


@lru_cache(maxsize=None)
def _tracked(root: str) -> frozenset[str]:
    r = subprocess.run(["git", "-C", root, "ls-files", "-z"], capture_output=True)
    return frozenset(r.stdout.decode(errors="replace").split("\0")) if r.returncode == 0 else frozenset()


def team_ok(rel: str) -> bool:
    """A file a team instance may hold: a project's memory (no code, not its MEMORY.md: Claude
    Code puts that index into every prompt as the user's own memory, so a member's lines there
    would reach the others unmarked; the others' memory files reach the agent marked as their
    notes, session.team_brief, news) and the project's shared agent files and private docs."""
    parts = rel.split("/")
    if parts[:2] == ["claude", "projects"] and len(parts) > 3:
        return (len(parts) == 4 and parts[3] in TEAM_PROJECT_FILES) or (len(parts) > 4 and parts[3] in PROJECT_DIRS)
    return (parts[:2] == ["claude", "memory"] and len(parts) > 3 and not runs_code(rel)
            and parts[3:] != ["MEMORY.md"])


def pairs(projects: list[core.Project], team: bool = False) -> dict[str, str]:
    """{state path: local path} of everything synced from this machine (team: into a team
    instance, only what team_ok lets through)."""
    h, m = core.home(), {}
    for prefix, (sub, files, dirs) in ({} if team else GLOBAL).items():
        base = os.path.join(h, sub)
        rels = [f for f in files] + [r for d in dirs for r in _walk(base, d)]
        for r in rels:
            m[f"claude/{prefix}/{r}"] = os.path.join(base, *r.split("/"))
    for name, (sub, files) in ({} if team else PER_OS).items():
        for f in files:
            m[f"claude/os/{core.OS}/{name}/{f}"] = os.path.join(h, sub, f)
    for p in projects:
        mem = os.path.join(h, ".claude", "projects", slug(p.root), "memory")
        for r in _walk(mem, "."):
            m[f"claude/memory/{p.name}/{r.removeprefix('./')}"] = os.path.join(mem, *r.split("/"))
        tracked = _tracked(p.root)
        rels = (TEAM_PROJECT_FILES if team else PROJECT_FILES) + [r for d in PROJECT_DIRS for r in _walk(p.root, d)]
        for r in rels:
            if r not in tracked:
                m[f"claude/projects/{p.name}/{r}"] = os.path.join(p.root, *r.split("/"))
    return {k: v for k, v in m.items() if not SKIP.search(k) and (not team or team_ok(k))}


def _exclude(root: str, rel: str) -> None:
    """Keep a restored agent file out of git: its top entry goes into .git/info/exclude."""
    top = rel.split("/")[0] + ("/" if "/" in rel else "")
    r = subprocess.run(["git", "-C", root, "rev-parse", "--git-path", "info/exclude"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return
    path = os.path.join(root, r.stdout.strip())
    text = open(path).read() if os.path.isfile(path) else ""
    if top not in text.splitlines():
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(("\n" if text and not text.endswith("\n") else "") + top + "\n")


def allowed(parts: list[str], team: bool = False) -> bool:
    """A state path claude push could have produced: anything else in the state repo (written
    by someone else) never becomes a file here (~/.ssh, a project's .git/hooks, ...)."""
    if any(x in ("", ".", "..") or "\\" in x or ":" in x for x in parts) or SKIP.search("/".join(parts)):
        return False
    if team and not team_ok("/".join(parts)):
        return False
    if parts[:3] == ["claude", "global", "claude"] and len(parts) > 3:
        files, dirs = GLOBAL["global/claude"][1:]
        return (len(parts) == 4 and parts[3] in files) or (len(parts) > 4 and parts[3] in dirs)
    if parts[:2] == ["claude", "os"] and len(parts) == 5:
        return parts[3] in PER_OS and parts[4] in PER_OS[parts[3]][1]
    if parts[:2] == ["claude", "memory"] and len(parts) > 3:
        return True
    if parts[:2] == ["claude", "projects"] and len(parts) > 3:
        return (len(parts) == 4 and parts[3] in PROJECT_FILES) or (len(parts) > 4 and parts[3] in PROJECT_DIRS)
    return False


def _from_state(rel: str, projects: dict[str, core.Project], team: bool = False) -> str | None:
    """Where a stored file goes on this machine (None: not here)."""
    h = core.home()
    parts = rel.split("/")
    if not allowed(parts, team):
        return None
    if parts[:2] == ["claude", "global"] and len(parts) > 3 and parts[2] == "claude":
        return os.path.join(h, "." + parts[2], *parts[3:])
    if parts[:2] == ["claude", "os"] and len(parts) > 4:
        return os.path.join(h, "." + parts[3], *parts[4:]) if parts[2] == core.OS else None
    if parts[:2] == ["claude", "memory"] and len(parts) > 3 and parts[2] in projects:
        return os.path.join(h, ".claude", "projects", slug(projects[parts[2]].root), "memory", *parts[3:])
    if parts[:2] == ["claude", "projects"] and len(parts) > 3 and parts[2] in projects:
        p = projects[parts[2]]
        return None if "/".join(parts[3:]) in _tracked(p.root) else os.path.join(p.root, *parts[3:])
    return None


def resolved(rel: str, local: str, sh: str | None, sync: dict) -> bool:
    """A conflict merged by hand: the .dc-remote copy pull wrote for this stored version is gone."""
    return (sync.get(rel + "#conflict") == sh and not os.path.exists(local + ".dc-remote")
            and not os.path.exists(local + ".dc-remote-2"))


def _key() -> bytes | None:
    try:
        return core.mac_key()
    except core.Fail as e:
        say(f"claude: no age key, nothing signed or taken from the state repo ({e})")
        return None


def _lines(data: bytes | None) -> list[str] | None:
    """Lines as git merge-file sees them: split on \\n only (str.splitlines also breaks on \\r)."""
    if data is None or b"\0" in data:
        return None
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return None
    parts = text.split("\n")
    return [s + "\n" for s in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _only_adds(base: list[str], new: list[str]) -> bool:
    import difflib
    ops = difflib.SequenceMatcher(None, base, new, autojunk=False).get_opcodes()
    return all(op in ("equal", "insert") for op, *_ in ops)


def merge(base: bytes | None, local: bytes, remote: bytes) -> bytes | None:
    """Both sides' lines, when each only added lines to base (two members noting something at
    once); None for anything else (an edit, a removal, binary, no base): a .dc-remote then."""
    b, mine, theirs = _lines(base), _lines(local), _lines(remote)
    if b is None or mine is None or theirs is None or not (_only_adds(b, mine) and _only_adds(b, theirs)):
        return None
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for name, data in (("local", local), ("base", base or b""), ("remote", remote)):
            paths.append(os.path.join(d, name))
            with open(paths[-1], "wb") as f:
                f.write(data)
        r = subprocess.run(["git", "merge-file", "--union", "-p", *paths], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def _base(rel: str) -> str:
    """A team instance's copy of what this machine last synced of rel (the merge base)."""
    return os.path.join(core.INSTANCE.dir, "base", *rel.split("/"))


WEB_SIDE = ".dc-remote-web"   # <rel>.dc-remote-web in the state: a web sandbox's copy of a file it could not merge


def _web_side(rel: str, projects: dict[str, core.Project], sync: dict, key: bytes | None) -> None:
    """A PC's pull of a sandbox's side copy: written next to the local file as <name>.dc-remote
    to read (never applied: a sandbox's code stays unapplied), once per stored version; sync's
    <side>#conflict says which one, so push can drop it from the state when that is deleted."""
    local = _from_state(rel[:-len(WEB_SIDE)], projects)
    stored = os.path.join(core.STATE, *rel.split("/"))
    sh = core.file_sha(stored)
    if not (key and core.signed(rel, key)):
        return
    mark = sync.get(rel + "#conflict")
    if not (local and os.path.isfile(local)):   # nothing here to put it next to: say so, once per version
        if mark != "seen:" + str(sh):
            sync[rel + "#conflict"] = "seen:" + str(sh)
            say(f"a web sandbox's conflict copy is waiting in the state at {rel} (no local file for it "
                "here: unknown or unmounted project?); read it with git in the state repo")
        return
    if mark == sh or (os.path.exists(local + ".dc-remote") and mark is None):
        return
    core.write(local + ".dc-remote", core.read(stored))
    sync[rel + "#conflict"] = sh
    say(f"conflict from a web sandbox: its copy of {local} is in {local}.dc-remote (read it, merge "
        "what you need, delete the .dc-remote)")


def _mergeable(team: bool, rel: str) -> bool:
    """Memory (both kinds of state) and, in the personal one, CLAUDE.md files; never code."""
    if team:
        return rel.startswith("claude/memory/")
    return (rel.startswith("claude/memory/") or rel.endswith("/CLAUDE.md")) and not runs_code(rel)


MAX_DELETIONS = 5   # per run, both kinds together


def _norm(local: str) -> str:
    return os.path.normcase(os.path.normpath(local))


def _record(sync: dict, rel: str, sha: str | None, local: str) -> None:
    """Notes what rel was at the last sync and where it lived (rel#path: a project moved on
    this machine, or a file that vanished from its place, must not read as a deletion)."""
    sync[rel] = sha
    sync[rel + "#path"] = _norm(local)


def _base_sha(sync: dict, rel: str, local: str) -> str | None:
    """The hash at the last sync; None when the project now lives elsewhere (its file there
    is new to this machine). Entries from before #path existed count as the same place."""
    return None if sync.get(rel + "#path", _norm(local)) != _norm(local) else sync.get(rel)


def _wiped(sync: dict, projects: dict[str, core.Project], team: bool = False) -> set[str]:
    """Projects none of whose synced agent files exist here any more: a wiped checkout
    (`git clean -fdx` keeps .git/info/exclude, so _marked cannot tell), not deletions. Once per
    run. The trade-off: a project's only synced file, deleted on purpose, is restored from
    the state (delete it there by hand); deletions propagate while another file is present."""
    present: dict[str, bool] = {}
    for rel in sync:
        parts = rel.split("/")
        if (parts[:2] != ["claude", "projects"] or len(parts) < 4 or parts[2] not in projects
                or rel.endswith(("#path", "#conflict")) or rel + "#path" not in sync):
            continue
        local = _from_state(rel, projects, team)
        present[parts[2]] = present.get(parts[2], False) or bool(local and os.path.exists(local))
    return {n for n, here in present.items() if not here}


def _marked(rel: str, projects: dict[str, core.Project], wiped: set[str] | frozenset = frozenset()) -> bool:
    """False for a project's agent file whose checkout does not list it in .git/info/exclude
    (what _exclude writes on a restore): a fresh clone, where a missing file is no deletion.
    False too for a project in wiped (see _wiped), for a project with no .git (an unmounted
    folder looks like that) and, like all of these, only matters for a file missing here.
    True for everything else. A file first made here has no entry until a restore writes one:
    it is then never unstored (the safe side) and a pull restores it if missing."""
    parts = rel.split("/")
    if parts[:2] != ["claude", "projects"] or parts[2] not in projects:
        return True
    if parts[2] in wiped:
        return False
    root = projects[parts[2]].root
    if not os.path.exists(os.path.join(root, ".git")):
        return False
    top = parts[3] + ("/" if len(parts) > 4 else "")
    r = subprocess.run(["git", "-C", root, "rev-parse", "--git-path", "info/exclude"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return True
    try:
        with open(os.path.join(root, r.stdout.strip())) as f:
            return top in f.read().splitlines()
    except OSError:
        return False


def _gone(sync: dict, rel: str, local: str, projects: dict[str, core.Project],
          wiped: set[str] | frozenset = frozenset()) -> str | None:
    """_deletion plus the proof it cannot give: a state deletion needs a commit that deleted the
    file (an empty or recreated state repo proves nothing), never of code, and in a project only
    with its git repo there; a code file is removed from the state only by a PC; a file
    missing from a project in wiped, or not listed in its .git/info/exclude (_marked), is
    never unstored."""
    stored = os.path.join(core.STATE, *rel.split("/"))
    lh, sh = core.file_sha(local), core.file_sha(stored)
    what = _deletion(sync, rel, local, lh, sh)
    if what == "unstore" and ((runs_code(rel) and (core.EPHEMERAL or core.CI)) or not _marked(rel, projects, wiped)):
        return None
    if what == "unlink":
        parts = rel.split("/")
        if runs_code(rel):
            return None
        if parts[:2] == ["claude", "projects"] and (parts[2] not in projects or not os.path.exists(
                os.path.join(projects[parts[2]].root, ".git"))):
            return None
        # the last commit touching the file must be the one that deleted it (not an old deletion)
        last = core.out(core.git("log", "-1", "--format=%H", "--", rel, cwd=core.STATE, check=False))
        dele = core.out(core.git("log", "-1", "--diff-filter=D", "--format=%H", "--", rel,
                                 cwd=core.STATE, check=False))
        if not last or last != dele:
            return None
    return what


def _deletion(sync: dict, rel: str, local: str, lh: str | None, sh: str | None) -> str | None:
    """"unstore" (deleted here, the state still holds what was synced) or "unlink" (deleted in
    the state, the local file is what was synced); only at the recorded place with its folder
    still there, so a moved project or an unmounted drive never deletes anything."""
    if sync.get(rel + "#path") != _norm(local) or not os.path.isdir(os.path.dirname(local)):
        return None
    if lh is None and sh is not None and sync.get(rel) == sh:
        return "unstore"
    if sh is None and lh is not None and sync.get(rel) == lh:
        return "unlink"
    return None


def _synced(team: bool, rel: str, data: bytes) -> None:
    if _mergeable(team, rel) and core.file_sha(_base(rel)) != core.sha(data):
        core.write(_base(rel), data)


def _try_merge(team: bool, rel: str, local: str, stored: str) -> bytes | None:
    if not _mergeable(team, rel):
        return None
    try:
        base = core.read(_base(rel))
    except OSError:
        base = None
    return merge(base, core.read(local), core.read(stored))


def groups() -> list[tuple[core.Instance, list[core.Project]]]:
    """The known projects by state instance, the personal one first (always, for ~/.claude).
    A project whose binding is wrong goes nowhere until it is fixed."""
    core.use(core.PERSONAL)
    core.ensure_state()
    by: dict[str | None, list[core.Project]] = {None: []}
    for p in core.known_projects():
        try:
            team = core.instance_for(p).team
        except core.Fail as e:
            say(f"claude: {p.name} not synced: {e}")
            continue
        by.setdefault(team, []).append(p)
    personal = by.pop(None)
    me = self_project()
    if me and me.name not in {p.name for p in personal}:
        personal.append(me)
    return [(core.PERSONAL, personal)] + [(core.Instance(t), ps) for t, ps in sorted(by.items())]


def self_project() -> core.Project | None:
    """devcloud's own clone as the project "devcloud", for its agent memory and files only
    (core.project leaves it out); None when it is no git clone."""
    if not os.path.exists(os.path.join(core.ROOT, ".git")):
        return None
    return core.Project(os.path.normpath(core.ROOT), "devcloud", None)


def _each(fn, quiet: bool) -> None:
    for inst, projects in groups():
        core.use(inst)
        try:
            fn(inst, projects, quiet)
        except core.Fail as e:
            if not inst.team:
                raise
            say(f"claude: team {inst.team}: {e}")   # the personal state is already done
        finally:
            core.use(core.PERSONAL)


CONFLICTS: list[str] = []   # local paths stuck in conflict during this push/pull run


def _note_conflicts() -> None:
    """~/.claude/dc-sync-conflicts lists them (the session-start hook reads it); gone when there are none."""
    f = os.path.join(core.home(), ".claude", "dc-sync-conflicts")
    try:
        if CONFLICTS:
            core.write(f, ("\n".join(dict.fromkeys(CONFLICTS)) + "\n").encode())
        elif os.path.exists(f):
            os.remove(f)
    except OSError:
        pass   # a note must never fail the sync


def push(quiet: bool = False) -> None:
    CONFLICTS.clear()
    _each(_push, quiet)
    _note_conflicts()


def pull(quiet: bool = False) -> None:
    from . import hooks
    hooks.write_root()   # before a pulled settings.json drops env.DEVCLOUD on a machine that had it
    CONFLICTS.clear()
    _each(_pull, quiet)
    _note_conflicts()


def _push(inst: core.Instance, projects: list[core.Project], quiet: bool, again: bool = False) -> None:
    team = bool(inst.team)
    if team:   # groups() pulled the personal state already
        core.ensure_state()
    key = _key()
    if key and not team and not os.environ.get("CLAUDE_CODE_REMOTE") and not core.CI:
        try:
            core.vouch_self(key)
        except Exception as e:   # the memory sync below must still happen
            say(f"claude: devcloud not vouched for ({e})")
    sync = core.load_sync()   # after vouch_self: its commit may have repaired (reset) the state and the sync file
    before = dict(sync)
    changed, conflicts = [], []
    todo = pairs(projects, team)
    byname = {p.name: p for p in projects}
    wiped = _wiped(sync, byname, team)
    if not team:   # a deleted file may not be in pairs (walked dirs): its sync entry still says where it was
        for rel in list(sync):
            if rel.startswith("claude/") and not rel.endswith(("#path", "#conflict")) and rel not in todo:
                local = _from_state(rel, byname)
                if local and not os.path.exists(local):
                    todo[rel] = local
    cands = {} if team else {rel: g for rel, local in sorted(todo.items())
                             if (g := _gone(sync, rel, local, byname, wiped))}
    if len(cands) > MAX_DELETIONS:   # all or nothing: neither deleted nor re-stored, by hand
        skipped, held, cands = [r.removeprefix("claude/") for r in cands], set(cands), {}
    else:
        skipped, held = [], set()
    removed = []
    if not team and not core.EPHEMERAL:   # a sandbox's side copy whose .dc-remote was dealt with: gone
        for k in [k for k in sync if k.endswith(WEB_SIDE + "#conflict") and k.startswith("claude/")]:
            side = k[:-len("#conflict")]
            base = _from_state(side[:-len(WEB_SIDE)], byname)
            if str(sync[k]).startswith("seen:"):   # only announced, never put next to a file
                continue
            if base and not os.path.exists(base + ".dc-remote"):
                if core.file_sha(os.path.join(core.STATE, *side.split("/"))) == sync[k]:
                    core.git("rm", "-q", "-f", "--ignore-unmatch", "--", side, f"{core.SIGS}/{side}.sig",
                             f"{core.SIGS}/{side}.pcsig", cwd=core.STATE)
                    removed.append(side)
                del sync[k]
    for rel, local in sorted(todo.items()):
        stored = os.path.join(core.STATE, *rel.split("/"))
        lh, sh = core.file_sha(local), core.file_sha(stored)
        if rel in cands or rel in held:
            if rel in cands:
                if cands[rel] == "unstore":
                    core.git("rm", "-q", "-f", "--ignore-unmatch", "--", rel, f"{core.SIGS}/{rel}.sig",
                             f"{core.SIGS}/{rel}.pcsig", cwd=core.STATE)
                    for f in (stored, core._sig_file(rel), core._pcsig_file(rel), _base(rel)):
                        try:
                            os.remove(f)
                        except OSError:
                            pass
                    say(f"claude push: {rel.removeprefix('claude/')} deleted here, removed from the state")
                else:
                    try:
                        os.remove(local)
                    except OSError as e:   # keep its sync entries: the next run tries again
                        say(f"claude push: {rel.removeprefix('claude/')} not removed here ({e})")
                        continue
                    say(f"claude push: {rel.removeprefix('claude/')} deleted in the state, removed here")
                removed.append(rel)
                for k in (rel, rel + "#path", rel + "#conflict"):
                    sync.pop(k, None)
            continue
        base = None if lh is None and not _marked(rel, byname, wiped) else _base_sha(sync, rel, local)
        what = core.decide(lh, base, sh)
        if what == "conflict" and resolved(rel, local, sh, sync):
            what = "take_local"
        if what == "conflict" and key and core.signed(rel, key):
            merged = _try_merge(team, rel, local, stored)
            if merged is not None:   # both added lines: the union, here and stored
                core.write(local, merged)
                lh, what = core.file_sha(local), "take_local"
        if what == "take_local":
            core.write(stored, core.read(local))
            changed.append(rel)
            _record(sync, rel, lh, local)
            sync.pop(rel + "#conflict", None)
            _synced(team, rel, core.read(local))
        elif what == "same" and lh:
            _record(sync, rel, lh, local)
            _synced(team, rel, core.read(local))
        elif what == "conflict":
            conflicts.append(rel)
            CONFLICTS.append(local)
            if core.EPHEMERAL and not team and key:   # the sandbox dies with this copy: keep it in the state
                side = rel + WEB_SIDE
                core.write(os.path.join(core.STATE, *side.split("/")), core.read(local))
                changed.append(side)
                sig = core.sign(side, key)
                if sig:
                    changed.append(sig)
        if key and what in ("take_local", "same") and lh:
            sig = core.sign(rel, key)        # this machine's own copy: vouched for
            if sig:
                changed.append(sig)
            if not team and runs_code(rel) and core.has_signer():
                try:   # code: a PC's own copy (a failure must not stop the commit below)
                    sig = core.pc_sign_file(rel)
                except (core.Fail, OSError) as e:
                    sig = None
                    say(f"claude push: {rel} not PC-signed ({e}); `dc trust` after fixing it")
                if sig:
                    changed.append(sig)
    if changed or removed:
        lost = core.commit_state(f"claude: {len(changed)} file(s)"
                                 + (f", {len(removed)} removed" if removed else ""), changed,
                                 repair=not again)
        if lost is not None:   # the state was reset to the remote: take its sync entries back,
            fresh = core.load_sync()   # so these files are stored again by a second push
            for rel in lost:
                if rel.startswith("claude/"):
                    for k in (rel, rel + "#path"):
                        src = fresh if k == rel else before   # #path as it was before this run
                        if k in src:
                            sync[k] = src[k]
                        else:
                            sync.pop(k, None)
            core.save_sync(sync)
            return _push(inst, projects, quiet, True)   # once more now: a dying sandbox loses its memory
    core.save_sync(sync)
    if skipped:
        say(f"claude push: more than {MAX_DELETIONS} deletions at once, skipped: {', '.join(skipped)}; "
            "delete by hand")
    for c in conflicts:
        say(f"conflict (changed here and elsewhere; dc claude pull, merge, delete the .dc-remote): {c}")
    if not quiet or changed:
        say(f"claude push{f' ({inst.team})' if team else ''}: {len(changed)} file(s) stored, "
            f"{len(conflicts)} conflict(s)")


def _pull(inst: core.Instance, project_list: list[core.Project], quiet: bool) -> list[tuple[str, str]]:
    """Returns (local path, "updated" | "merged" | "conflict") of what came from elsewhere."""
    team = bool(inst.team)
    if team:   # groups() pulled the personal state already
        core.ensure_state()
    projects = {p.name: p for p in project_list}
    sync = core.load_sync()
    key = _key()
    base = os.path.join(core.STATE, "claude")
    wiped = _wiped(sync, projects, team)
    written, conflicts, code, unsigned, not_pc = 0, 0, [], [], []
    got: list[tuple[str, str]] = []
    for rel in sorted("claude/" + r for r in _walk(base, ".") if not SKIP.search(r)):
        rel = rel.replace("claude/./", "claude/")
        if rel.endswith(WEB_SIDE):   # not a file to sync: a sandbox's copy to read
            if not (team or core.EPHEMERAL):
                _web_side(rel, projects, sync, key)
            continue
        local = _from_state(rel, projects, team)
        if not local:
            continue
        stored = os.path.join(core.STATE, *rel.split("/"))
        lh, sh = core.file_sha(local), core.file_sha(stored)
        base = None if lh is None and not _marked(rel, projects, wiped) else _base_sha(sync, rel, local)
        what = core.decide(lh, base, sh)
        if what == "conflict" and core.EPHEMERAL and rel not in sync:
            what = "take_state"   # a fresh sandbox's own defaults (settings.json) give way to the stored setup
        if what in ("take_state", "conflict") and not (key and core.signed(rel, key)):
            unsigned.append(rel.removeprefix("claude/"))
            continue
        if what in ("take_state", "conflict") and runs_code(rel) and not team and not core.pc_signed(rel):
            not_pc.append(rel.removeprefix("claude/"))   # code the age key alone vouches for
            continue
        if what == "conflict" and resolved(rel, local, sh, sync):
            continue                # merged by hand: the next push stores it
        if what == "conflict":
            merged = _try_merge(team, rel, local, stored)
            if merged is not None:   # both added lines: the union here, the next push stores it
                core.write(local, merged)
                _record(sync, rel, sh, local)
                _synced(team, rel, core.read(stored))
                written += 1
                got.append((local, "merged"))
                continue
        if what == "take_state":
            core.write(local, core.read(stored))
            _synced(team, rel, core.read(stored))
            if rel.startswith("claude/projects/"):
                parts = rel.split("/")
                _exclude(projects[parts[2]].root, "/".join(parts[3:]))
            _record(sync, rel, sh, local)
            written += 1
            got.append((local, "updated"))
            if runs_code(rel):
                code.append(rel.removeprefix("claude/"))
        elif what == "same":
            _record(sync, rel, sh, local)
            _synced(team, rel, core.read(stored))
        elif what == "conflict":
            target = local + ".dc-remote"
            if sync.get(rel + WEB_SIDE + "#conflict") and os.path.exists(target) \
                    and not str(sync[rel + WEB_SIDE + "#conflict"]).startswith("seen:"):
                target += "-2"   # that one holds a web sandbox's copy still to be read
            core.write(target, core.read(stored))
            sync[rel + "#conflict"] = sh
            say(f"conflict: kept {local}, the stored copy is in {target}")
            conflicts += 1
            CONFLICTS.append(local)
            got.append((local, "conflict"))
    core.save_sync(sync)
    if not quiet or written or conflicts:
        say(f"claude pull{f' ({inst.team})' if team else ''}: {written} file(s) updated, "
            f"{conflicts} conflict(s)")
    if code:   # hooks, tools, settings: always shown
        say(f"claude pull: code from the state repo (hooks, tools): {', '.join(code)}")
    if unsigned:   # stored by something without the age key: never applied
        say(f"claude pull: NOT applied, stored without the age key (read the state repo's history; "
            f"`dc trust` if it was you): {', '.join(unsigned)}")
    if not_pc and core.EPHEMERAL and core.signer_pub() is None:
        say(f"claude pull: NOT applied, no PC signing key pinned here (add {core.SIGNER_ENV} from "
            f"`dc web-env` on the PC to this environment's variables): {', '.join(not_pc)}")
    elif not_pc:   # code a web session or a runner stored: a PC takes it only after reading it
        say(f"claude pull: NOT applied, code not stored by a PC (a web session?): read it in the "
            f"state repo, then `dc trust` here to take it: {', '.join(not_pc)}")
    return got


CODE_DIRS = ("tools", "hooks", "skills", "commands", "agents", "plugins")   # run commands or grant tools


def runs_code(rel: str) -> bool:
    """Everything but plain notes counts as code (scripts, settings, web-setup.sh, a project's
    helper scripts): a PC must have stored it. Notes: *.md/*.txt outside the code dirs,
    keybindings.json and themes."""
    parts = rel.split("/")   # claude/<kind>/<project or group>/...: a project's name is no dir
    if any(d in parts[3:-1] for d in CODE_DIRS):
        return True
    if parts[-1] == "keybindings.json" or "themes" in parts[:-1]:
        return False
    return not parts[-1].endswith((".md", ".txt"))
