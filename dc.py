"""devcloud: secrets, Google Drive, the Claude setup, CPU and GPU jobs, the same on every machine.

  dc setup                  tools (age, gh, rclone) into .dc/, GitHub sign-in, the state repo,
                            the age key (the first machine creates it)
  dc setup --web [--prep OWNER/REPO=CMD]...
                            Claude Code web setup script: tools + hooks (web-boot.sh) that finish
                            the setup at SessionStart, where the environment variables exist;
                            --prep clones a public repo to ~/dc-prep/REPO and runs CMD there, so
                            the environment's cached image keeps what it downloads (the session's
                            .claude/web-setup.sh finds it in $DC_PREP)
  dc check                  what is set up here
  dc test                   unit tests
  dc key                    prints the age key (to copy to another machine or a cloud
                            environment's DC_AGE_KEY)
  dc key join [CODE]        gets the age key from another machine of yours (codes both ways)
  dc key add [CODE]         on a machine that has the key: sends it to the one that showed CODE
  dc key rotate             a new age key, every secret in the state repo re-encrypted to it
  dc key [rotate] --team ORG    the same for a team's key

  dc hooks                  installs or updates the Claude Code hooks (dc setup does it too)
  dc team init ORG          a team's state repo (<org>/devcloud-state) and key, once
  dc team join ORG [TEAMCODE]  joins: a request and your code, then (with the team code) the invite
  dc team add ORG LOGIN CODE  invites a requester (their code proves it) and prints the team code
  dc team join ORG KEYFILE|-  joins with the team key itself (or DC_TEAM_KEY_<ORG>)
  dc team token ORG         stores a GitHub token for the team's repos (stdin)
  dc team bind|unbind ORG   the current project uses the team's state (writes .devcloud.json:
                            commit it; each member binds once) / its personal state again
  dc team who ORG           who is working on the team's projects now
  dc team leave ORG         removes the team from this machine (unbind its projects first)

  dc secrets pull|push      the project's .env <-> the state repo (lines after `# dc: local`
                            stay here); --force on a conflict
  dc secrets gh             the project's secrets + the global groups its .env names in
                            DC_GLOBAL (e.g. `DC_GLOBAL=drive modal kaggle`) as the Actions
                            secret DC_ENV (removed when empty)
  dc secrets set [--global] KEY=VALUE...   /  dc secrets unset --global KEY...

  dc drive login [ID SECRET] Google sign-in (browser, scope drive.file), own OAuth client (stored
                            one reused without ID SECRET); global secrets
  dc drive push|pull [PATH...]   project files <-> <Drive>/Projects/<project>/, checked by sha256
  dc drive forget [--delete] PATH...
  dc drive ls [--dirs|--files] [REMOTE]  /  get REMOTE [LOCAL_DIR]  /  put LOCAL REMOTE [--include P]

  dc claude pull|push [--quiet]   ~/.claude, memory and the projects' agent files
  dc clone                  clones the registered projects missing here (into each one's recorded path,
                            else CLAUDE_PROJECTS_DIR, the folder devcloud lives in, or ~/Projects),
                            with their .env and agent files; dc setup does it too
  dc trust                  sign the state repo's files as they are (after reading them)
  dc vouched REPO SHA       exit 0 when a PC (its signing key) vouched for that commit (web-boot.sh)
  dc account [save NAME | use NAME | next]
                            Claude Code accounts on this machine: save the signed-in one, switch
                            to another without the browser (settings, memory, sessions shared)
  dc web-env [--copy]       what to paste into claude.ai for a web environment (per account);
                            --copy puts each block on the clipboard in turn
  dc token [pc|web|state]   a new fine-grained GitHub token through its pre-filled page (this
                            machine's; web: DC_GH_TOKEN, state: DC_GH_STATE_TOKEN of web sessions)
  dc report push FILE       a web session's boot report into the state repo (dc-hook.sh)
  dc report [show]          the project's last web boot report, read on another machine
  dc session start|claim|beat|end|prompt SID  hooks: web branches into the PC's branch, a warning when another
                            session is active on the project (dc-hook.sh)

  dc init                   the project's .github/workflows/dc.yml: written, committed, pushed (asks), .env stored, secret set
  dc run [--os RUNNER] [--in REMOTE[:LOCAL]] [--out LOCAL[:REMOTE]] [--artifact PATH]
         [--no-wait] -- COMMAND...      one job on GitHub Actions (the pushed commit)
  dc run --each [...] "CMD1" "CMD2"...  one job per command, in parallel
  dc brief [--in ..] [--out ..] -- COMMAND...   the same job as a task for a Claude Code
                            web session (when Actions does not fit)
  dc gc [--all] [--dry-run]  trims the Actions history (this project; --all: devcloud and every
                            registered project) to the newest success of each workflow, at most
                            6; failures stay a day, dc runs never stay (dc-hook.sh end runs it)

  dc gpu [--long] [--gpu TYPE] JOB.json --in FILE... --out DIR [-- ARGS...]
                            one GPU job on Modal, then Kaggle, then Colab (manual); JOB.json
                            and the script's contract: devcloud/gpu.py
  dc gpu login modal|kaggle the provider's token through its browser sign-in, into the global secrets
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from devcloud import account, claude, core, device, drive, gpu, run, secrets, session, team, web  # noqa: E402
from devcloud.core import Fail, say  # noqa: E402


def web_hooks() -> None:
    """Points ~/.claude/settings.json's SessionStart/Stop/SessionEnd at web-boot.sh, keeping
    everything else in it (a web sandbox's setup script: no token yet, see web-boot.sh)."""
    p = os.path.join(core.home(), ".claude", "settings.json")
    try:
        s = json.loads(core.read(p))
    except (OSError, ValueError):
        s = {}
    boot = os.path.join(core.ROOT, "web-boot.sh")
    hooks = s.setdefault("hooks", {})
    for event, arg in (("SessionStart", "start"), ("UserPromptSubmit", "prompt"), ("Stop", "stop"),
                       ("SessionEnd", "end")):
        keep = [g for g in hooks.get(event, []) if "web-boot.sh" not in json.dumps(g)]
        hooks[event] = keep + [{"hooks": [{"type": "command", "command": f'sh "{boot}" {arg}'}]}]
    core.write(p, (json.dumps(s, indent=2) + "\n").encode())
    say(f"web hooks in {p}")


def prep(specs: list[str]) -> None:
    """Each OWNER/REPO=CMD: clone (or update) the public repo into ~/dc-prep/REPO and run CMD in
    it. A failure is reported, not fatal: the session's own setup still runs."""
    for spec in specs:
        repo, _, cmd = spec.partition("=")
        d = os.path.join(os.path.expanduser("~"), "dc-prep", repo.rsplit("/", 1)[-1])
        if os.path.isdir(os.path.join(d, ".git")):
            r = core.run(["git", "-C", d, "pull", "-q", "--ff-only"], check=False)
        else:
            r = core.run(["git", "clone", "-q", f"https://github.com/{repo}", d], check=False)
        rc = r.returncode or (subprocess.call(["sh", "-c", cmd], cwd=d, stdin=subprocess.DEVNULL) if cmd else 0)
        say(f"prep {repo}: {'ok' if rc == 0 else f'failed ({rc})'}")


def clone() -> list:
    """Clones the registered projects missing here, each with its .env (agent files come with one
    claude.pull at the end)."""
    core.ensure_state()
    core.ensure_key()
    cloned = core.clone_missing()
    for p in cloned:
        try:
            secrets.pull(p)
        except core.Fail as e:
            say(f"warning: {p.name}: {e}")
    return cloned


def setup(ci: bool, in_web: bool = False, preps: list[str] | None = None) -> int:
    core.setup_tools()
    if in_web:
        web_hooks()
        prep(preps or [])
        return 0
    if ci:
        return 0
    broad = False
    if not core.gh_token():
        if not core.tty():
            # the browser sign-in would wait forever in a sandbox setup script or a job
            raise Fail("no GitHub token: set DC_GH_TOKEN (in a web sandbox: the environment's variables)")
        broad = core.login()
    core.own_fork(lambda q: core.tty() and run._yes(q))
    core.ensure_state()   # the broad token can still create the state repo
    if (core.tty() and not os.path.isfile(core.KEY) and os.path.isfile(core.recipients())
            and not os.environ.get(core.INSTANCE.key_env)):
        device.join()   # a second machine: the key comes from one that has it
        if not os.path.isfile(core.KEY):
            return 1
    core.ensure_key()
    if not ci and not in_web:
        core.ensure_signer()
    if broad:   # now narrow it: only the repos devcloud uses
        say("the browser token reaches every repo of your account; a fine-grained one reaches "
            "only the repos you pick")
        if run._yes("make the fine-grained one now?") and web.renew("pc"):
            core.logout()
            say("the browser token is no longer kept here; revoke it too: "
                "https://github.com/settings/applications (GitHub CLI)")
        else:
            say("later: `dc token`")
    p = core.project()
    if p:
        core.register(p)
    for f in core.private_files():   # files from before dc restricted them (Windows ACLs)
        core.restrict(f)
    try:
        clone()
    except core.Fail as e:
        say(f"warning: {e}")
    from devcloud import hooks
    os.makedirs(os.path.join(core.home(), ".claude"), exist_ok=True)
    try:   # agents, theme and settings first, so the hooks are ensured in the pulled settings.json
        claude.pull()
    except core.Fail as e:
        say(f"warning: {e}")
    try:
        for d in hooks.install(update=False):
            say(f"Claude Code hooks: {d}")
    except core.Fail as e:
        say(f"warning: {e}")
    return check()


def check() -> int:
    ok = lambda b: "yes" if b else "no"  # noqa: E731
    print(f"platform : {core.PLAT}{' (ephemeral)' if core.EPHEMERAL else ''}")
    print(f"tools    : " + ", ".join(f"{t}: {ok(os.path.isfile(core.tool(t)))}" for t in ("age", "gh", "rclone")))
    exp = core.token_expiry(refresh=True) if core.gh_token() else None
    when = f", expires {time.strftime('%Y-%m-%d', time.gmtime(exp))}" if exp else ""
    print(f"github   : token {ok(core.gh_token())}{when}")
    w = core.token_warning(exp, time.time())
    if w:
        print(f"WARNING  : {w}")
    st = os.path.isdir(os.path.join(core.STATE, ".git"))
    print(f"state    : {core.STATE if st else 'not cloned (dc setup)'}")
    print(f"age key  : {ok(os.path.isfile(core.KEY) or os.environ.get('DC_AGE_KEY'))}")
    for t in core.joined():
        print(f"team     : {t.team} (key {ok(os.path.isfile(t.key) or os.environ.get(t.key_env))}"
              f", projects here: {', '.join(t.bound()) or 'none'})")
        reqs = sorted(n[:-4] for n in os.listdir(os.path.join(t.state, "requests"))
                      if n.endswith(".pub")) if os.path.isdir(os.path.join(t.state, "requests")) else []
        if reqs:
            print(f"           waiting to join: {', '.join(reqs)} (`dc team add {t.team} LOGIN CODE`, "
                  "with the code each tells you)")
    if st and (os.path.isfile(core.KEY) or os.environ.get("DC_AGE_KEY")):
        core.ensure_key()
        g = secrets.parse(secrets.state_text(secrets.GLOBAL) or "")
        print(f"drive    : {ok(any(k.startswith(drive.PREFIX) for k in g))}")
    p = core.project()
    if p:
        has = os.path.isfile(os.path.join(p.root, ".github", "workflows", run.WORKFLOW))
        print(f"project  : {p.name} ({p.repo or 'no GitHub origin'}) at {p.root}; dc.yml: {ok(has)}")
    return 0


def _io(items: list[str]) -> list[str]:
    """--in REMOTE[:LOCAL] / --out LOCAL[:REMOTE] (paths relative to the project and its
    Drive folder) as 'a b' lines."""
    res = []
    for it in items:
        a, _, b = it.partition(":")
        if " " in a or " " in b:
            raise Fail(f"{it}: no spaces in --in/--out paths")
        res.append(f"{a} {b}".strip())
    return res


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "setup":
            preps = [rest[i + 1] for i, a in enumerate(rest[:-1]) if a == "--prep"]
            return setup("--ci" in rest, "--web" in rest, preps)
        if cmd == "check":
            return check()
        if cmd == "hooks":
            from devcloud import hooks
            done = hooks.install()
            say("Claude Code hooks: " + ("; ".join(done) if done else "all in place"))
            return 0
        if cmd == "token":
            kind = rest[0] if rest else "pc"
            if kind not in ("pc", "web", "state"):
                raise Fail("dc token [pc|web|state]")
            web.renew(kind)
            return 0
        if cmd == "web-env":
            if "--copy" in rest:
                web.copy_env(web.env_text())
                return 0
            sys.stdout.write(web.env_text())
            return 0
        if cmd == "key":
            if "--team" in rest:
                i = rest.index("--team")
                if i + 1 >= len(rest):
                    raise Fail("dc key [rotate] --team ORG")
                org = core.check_org(rest[i + 1])
                if org not in [t.team for t in core.joined()]:
                    raise Fail(f"this machine has not joined {org}")
                core.use(core.Instance(org))
                rest = rest[:i] + rest[i + 2:]
            if rest[:1] in (["join"], ["add"]) and core.INSTANCE.team:
                raise Fail("a team's key comes through `dc team join`")
            if rest[:1] == ["join"]:
                device.join(rest[1] if len(rest) > 1 else None)
                return 0
            if rest[:1] == ["add"]:
                device.add(rest[1] if len(rest) > 1 else None)
                return 0
            if rest[:1] == ["rotate"]:
                n = len(core.rotate_key())
                say(f"new age key in {core.KEY}, {n} file(s) re-encrypted and pushed. Update "
                    f"{core.INSTANCE.key_env} in every web environment (dc web-env), the other machines' "
                    "key files and your safe copy")
                return 0
            sys.stdout.write(core.read(core.KEY).decode())
            return 0
        if cmd == "ci":
            return run.ci()
        if cmd == "test":
            import unittest
            t = unittest.defaultTestLoader.discover(os.path.join(core.ROOT, "tests"))
            return 0 if unittest.TextTestRunner(verbosity=2).run(t).wasSuccessful() else 1

        if cmd in ("secrets", "drive", "report", "gpu", "run", "brief", "trust") and not core.CI:
            core.use(core.instance_for(core.project()))   # a team project: the team's state
            glob = (cmd in ("drive", "gpu") and rest[:1] == ["login"]) or (cmd == "secrets" and "--global" in rest)
            t = core.INSTANCE.team
            if t and glob and "--team" not in rest:
                raise Fail(f"this project uses the team {t}'s state, which every member reads: add "
                           "--team to write the team's global secrets, or run it outside the project")
            rest = [x for x in rest if x != "--team"] if glob else rest
            if t and cmd == "trust":
                say(f"trust: the team {t}'s state")
        ap = argparse.ArgumentParser(prog=f"dc {cmd}")
        if cmd == "team":
            ap.add_argument("action", choices=["init", "join", "add", "token", "bind", "unbind", "who", "leave"])
            ap.add_argument("org", nargs="?")
            ap.add_argument("keyfile", nargs="?")
            ap.add_argument("code", nargs="?")
            a = ap.parse_args(rest)

            def is_code(x: str | None) -> bool:
                return bool(x) and bool(team.CODE_RE.fullmatch(team._norm(x)))
            if a.action == "join" and is_code(a.org) and not a.keyfile:
                a.org, a.keyfile = None, a.org                 # dc team join TEAMCODE
            if a.action == "add" and not a.code and is_code(a.keyfile or a.org):
                a.org, a.keyfile, a.code = None, (a.org if a.keyfile else None), (a.keyfile or a.org)
            if not a.org and a.action not in ("join", "add", "token"):
                a.org = team.default_org(a.action not in ("init",))
            if a.action == "init":
                team.init(a.org)
            elif a.action == "join":
                team.join(a.org, a.keyfile)
            elif a.action == "add":
                team.add(a.org, a.keyfile, a.code)
            elif a.action == "token":
                team.store_token(a.org)
            elif a.action == "bind":
                p = core.need_project()
                if team.bind(p, a.org):
                    say(f"{p.name} bound to {a.org}: commit and push {core.PROJECT_FILE}")
                else:
                    say(f"{p.name} bound to {a.org} on this machine")
            elif a.action == "who":
                print("\n".join(team.who(a.org)))
            elif a.action == "leave":
                team.leave(a.org)
            else:
                team.unbind(core.need_project(), a.org)
                say(f"unbound; remove {core.PROJECT_FILE} from the project too, or it stops dc")
            return 0
        if cmd == "account":
            ap.add_argument("action", nargs="?", default="list", choices=["list", "save", "use", "next"])
            ap.add_argument("name", nargs="?")
            a = ap.parse_args(rest)
            if a.action in ("save", "use") and not a.name:
                raise Fail(f"dc account {a.action} NAME")
            if a.action == "save":
                account.save(a.name)
            elif a.action == "use":
                account.use(a.name)
            elif a.action == "next":
                n = account.after(account.active_name())
                if n:
                    print(n)
            else:
                account.show()
            return 0
        if cmd == "secrets":
            ap.add_argument("action", choices=["pull", "push", "gh", "set", "unset"])
            ap.add_argument("--global", dest="glob", action="store_true")
            ap.add_argument("--force", action="store_true")
            ap.add_argument("items", nargs="*")
            a = ap.parse_args(rest)
            core.ensure_state()
            core.ensure_key()
            if a.action in ("set", "unset"):
                if not a.glob:
                    raise Fail("only the global env is set this way; edit the project's .env and push")
                secrets.set_global({k.split("=", 1)[0]: (k.split("=", 1)[1] if a.action == "set" else None)
                                    for k in a.items})
                return 0
            p = core.need_project()
            core.register(p)
            {"pull": lambda: secrets.pull(p, a.force), "push": lambda: secrets.push(p, a.force),
             "gh": lambda: secrets.to_github(p)}[a.action]()
            return 0
        if cmd == "drive":
            ap.add_argument("action", choices=["login", "push", "pull", "forget", "ls", "get", "put"])
            ap.add_argument("items", nargs="*")
            ap.add_argument("--dirs", action="store_true")
            ap.add_argument("--files", action="store_true")
            ap.add_argument("--delete", action="store_true")
            ap.add_argument("--include", action="append", default=[])
            a = ap.parse_args(rest)
            if not core.CI:
                core.ensure_state()
                core.ensure_key()
            if a.action == "login":
                drive.login(a.items)
                return 0
            p = core.need_project()
            if a.action == "push":
                drive.push(p, a.items or ["."])
            elif a.action == "pull":
                drive.pull(p, a.items)
            elif a.action == "forget":
                drive.forget(p, a.items, a.delete)
            elif a.action == "ls":
                print("\n".join(drive.ls(p, a.items[0] if a.items else "",
                                         "dirs" if a.dirs else "files" if a.files else None)))
            elif a.action == "get":
                drive.get(p, a.items[0], a.items[1] if len(a.items) > 1 else ".")
            else:
                drive.put(p, a.items[0], a.items[1], a.include)
            return 0
        if cmd == "trust":
            for r in core.trust():
                say(f"trusted {r}")
            say("trust: done")
            return 0
        if cmd == "vouched":
            ap.add_argument("repo")
            ap.add_argument("sha")
            a = ap.parse_args(rest)
            core.ensure_state()
            if core.vouched(a.repo, a.sha, kind="pc"):
                return 0
            if core.EPHEMERAL and core.signer_pub() is None:
                say(f"no PC signing key pinned here: add {core.SIGNER_ENV} from `dc web-env` "
                    "(on the PC) to this environment's variables")
            return 1
        if cmd == "claude":
            ap.add_argument("action", choices=["pull", "push"])
            ap.add_argument("--quiet", action="store_true")
            a = ap.parse_args(rest)
            (claude.pull if a.action == "pull" else claude.push)(a.quiet)
            return 0
        if cmd == "clone":
            if clone():
                claude.pull()
            return 0
        if cmd == "session":
            ap.add_argument("action", choices=["start", "claim", "beat", "end", "prompt"])
            ap.add_argument("sid")
            ap.add_argument("--source", default="startup")
            a = ap.parse_args(rest)
            if a.action in ("start", "prompt"):
                for m in (session.start(a.sid, a.source) if a.action == "start" else session.prompt(a.sid)):
                    print(m)
            else:
                {"claim": session.claim, "beat": session.beat, "end": session.end}[a.action](a.sid)
            return 0
        if cmd == "report":
            ap.add_argument("action", nargs="?", default="show", choices=["show", "push"])
            ap.add_argument("file", nargs="?")
            a = ap.parse_args(rest)
            core.ensure_state()
            rel = f"reports/{core.need_project().name}-web.txt"
            dst = os.path.join(core.STATE, rel)
            if a.action == "push":
                if not a.file:
                    raise Fail("dc report push FILE")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                # plain text in the state repo: no token, key or .env value goes in
                vals = core.secret_values([os.path.join(core.need_project().root, ".env")])
                core.write(dst, core.redact(core.read(a.file).decode(errors="replace"), vals).encode())
                core.commit_state(f"report: {rel}", [rel])
                return 0
            if not os.path.isfile(dst):
                raise Fail(f"no {rel} yet (a web session writes it at SessionStart)")
            sys.stdout.write(core.read(dst).decode(errors="replace"))
            return 0
        if cmd == "init":
            run.init(core.need_project())
            return 0
        if cmd == "gpu" and rest[:1] == ["login"]:
            if rest[1:] not in (["modal"], ["kaggle"]):
                raise Fail("dc gpu login modal|kaggle")
            core.ensure_state()
            core.ensure_key()
            gpu.login(rest[1])
            return 0
        if cmd == "gpu":
            ap.add_argument("job")
            ap.add_argument("--in", dest="inp", nargs="+", action="extend", default=[])
            ap.add_argument("--out", required=True)
            ap.add_argument("--long", action="store_true")
            ap.add_argument("--gpu")
            cut = rest.index("--") if "--" in rest else len(rest)
            a, args = ap.parse_args(rest[:cut]), rest[cut + 1:]
            if a.gpu:
                os.environ["DC_GPU_TYPE"] = a.gpu
            if not core.CI:
                core.ensure_state()
                core.ensure_key()
            return gpu.dispatch(core.project(), a.job, a.inp, a.out, args, a.long)
        if cmd == "gc":
            ap.add_argument("--all", action="store_true")
            ap.add_argument("--dry-run", action="store_true")
            a = ap.parse_args(rest)
            run.gc(run.gc_repos(a.all), a.dry_run)
            return 0
        if cmd in ("run", "brief"):
            ap.add_argument("--os", default="ubuntu-latest")
            ap.add_argument("--in", dest="inp", action="append", default=[])
            ap.add_argument("--out", action="append", default=[])
            ap.add_argument("--artifact", action="append", default=[])
            ap.add_argument("--each", action="store_true")
            ap.add_argument("--no-wait", action="store_true")
            ap.add_argument("command", nargs=argparse.REMAINDER)
            a = ap.parse_args(rest)
            argv_cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
            if not argv_cmd:
                raise Fail("no command")
            commands = argv_cmd if a.each else [run.command_of(argv_cmd)]
            ins, outs = _io(a.inp), _io(a.out)
            p = core.need_project()
            if cmd == "brief":
                print("\n\n".join(run.brief(p, c, ins, outs) for c in commands))
                return 0
            return run.dispatch(p, commands, a.os, ins, outs, a.artifact, not a.no_wait)
        raise Fail(f"unknown command {cmd} (dc help)")
    except Fail as e:
        say(f"ERROR: {e}")
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
