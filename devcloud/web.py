"""What a Claude Code web environment needs, printed as plain lines to paste into claude.ai
(one environment per Claude account: switching accounts means creating it once more there).

The --prep lines (projects pre-built into the environment's image) live in the state repo,
web/prep.txt, one OWNER/REPO=CMD per line, so every machine prints the same environment.
"""
from __future__ import annotations

import base64
import getpass
import os
import re
import shlex
import urllib.error
import urllib.request
from urllib.parse import urlencode

from . import core

ALLOW = ["github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com",
         "pypi.org", "files.pythonhosted.org", "download.pytorch.org", "static.rust-lang.org",
         "crates.io", "static.crates.io", "www.kaggle.com", "kaggle.com", "modal.com",
         "api.modal.com", "www.googleapis.com", "oauth2.googleapis.com", "*.googleusercontent.com"]
PREP = "web/prep.txt"


def preps() -> list[str]:
    try:
        text = core.read(os.path.join(core.STATE, PREP)).decode()
    except OSError:
        return []
    return [s.strip() for s in text.splitlines() if s.strip() and not s.startswith("#")]


def token_link(name: str, owner: str, what: str, **perms: str) -> str:
    """GitHub's new fine-grained token page, filled in (the repositories are chosen there)."""
    q = urlencode({"name": name, "target_name": owner, "expires_in": "90", "description": what, **perms})
    return f"https://github.com/settings/personal-access-tokens/new?{q}"


def can_push(tok: str, repo: str) -> str | None:
    """None when tok may push to repo (git's push handshake, nothing written), else why not."""
    req = urllib.request.Request(f"https://github.com/{repo}.git/info/refs?service=git-receive-pack")
    req.add_header("Authorization", "Basic " + base64.b64encode(f"x-access-token:{tok}".encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=20):
            return None
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except OSError as e:
        return f"no answer from GitHub ({type(e).__name__})"


def can_set_secrets(tok: str, repo: str) -> str | None:
    """None when tok reads repo's Actions secrets key (Secrets permission on that repo)."""
    env = dict(core.gh_env(), GH_TOKEN=tok)
    r = core.run([core.tool("gh"), "api", f"repos/{repo}/actions/secrets/public-key", "-q", ".key_id"],
                 env=env, check=False)
    if r.returncode == 0:
        return None
    m = re.search(rb"HTTP \d{3}", r.stderr or b"")
    return m.group(0).decode() if m else "gh api failed"


def specs(o: str) -> dict:
    """kind: (token file, pre-filled page, repositories to choose, check(tok) -> None or why not)."""
    st = core.state_repo()
    return {
        "pc": (core.TOKEN, token_link("devcloud", o, "devcloud on this machine", contents="write",
                                      actions="write", secrets="write", workflows="write"),
               f"{o}/devcloud, {st} and your projects",
               lambda t: can_push(t, st) or can_set_secrets(t, f"{o}/devcloud")),
        "web": (core.WEB_TOKEN, token_link("devcloud web", o, "devcloud web sessions: projects and devcloud",
                                           contents="read", actions="write", secrets="write"),
                f"{o}/devcloud and your projects", lambda t: can_set_secrets(t, f"{o}/devcloud")),
        "state": (core.STATE_TOKEN, token_link("devcloud state", o, "devcloud web sessions: the state repo",
                                               contents="write"),
                  st, lambda t: can_push(t, st)),
    }


def renew(kind: str) -> bool:
    """A new token of that kind through its pre-filled page (dc token): True when one was kept."""
    if not core.tty():
        raise core.Fail("dc token asks for the token: run it in a terminal")
    path, link, repos, check = specs(core.owner())[kind]
    env = [v for v in ("DC_GH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(v)]
    if kind == "pc" and env:
        core.say(f"warning: {env[0]} is set and wins over {path}: unset it to use the new token")
    if not ask_token(path, link, repos, check, new=True):
        return False
    core.say(f"kept in {path}" + ("; paste it into DC_GH_TOKEN" if kind == "web" else
                                   "; paste it into DC_GH_STATE_TOKEN" if kind == "state" else "")
             + (" of each web environment (dc web-env)" if kind != "pc" else ""))
    return True


def ask_token(path: str, link: str, repos: str, check, new: bool = False) -> str | None:
    """A missing token, pasted in after its pre-filled page (interactive only) and checked
    (check(tok) -> None, or why not) before it is kept in path. The prompt never goes to
    stdout, which may be redirected (dc web-env > file)."""
    if not core.tty():
        return None
    head = f"a new {os.path.basename(path)}" if new else f"no {os.path.basename(path)} yet"
    core.say(f"{head}. Open {link}\n  choose 'Only select repositories': "
             f"{repos}; Generate, then paste it here (hidden; empty: skip)")
    while True:
        try:
            tok = getpass.getpass("token: ").strip()
        except EOFError:
            return None
        if not tok:
            return None
        why = check(tok)
        if why is None:
            core.write(path, tok.encode() + b"\n", private=True)
            return tok
        core.say(f"that token was refused ({why}): check its repositories and permissions, or paste another")


def clipboard(text: str) -> bool:
    """text on the system clipboard (False: no clipboard tool here)."""
    import shutil
    import subprocess
    for cmd in (["clip.exe"], ["pbcopy"], ["wl-copy"], ["xclip", "-selection", "clipboard"]):
        # clip.exe reads the console's code page: plain ASCII here (keys, URLs, a script)
        if shutil.which(cmd[0]) and subprocess.run(cmd, input=text.encode(), check=False).returncode == 0:
            return True   # else the next tool (wl-copy fails in an X11 session)
    return False


def copy_env(text: str) -> None:
    """dc web-env --copy: each block of env_text() on the clipboard in turn, Enter between."""
    if not core.tty():
        raise core.Fail("dc web-env --copy waits for Enter between the blocks: run it in a terminal")
    blocks = [b.split("\n", 1) for b in text.strip("\n").split("\n\n")]
    try:
        for head, *body in blocks:
            if not body or not head.endswith(":"):
                core.say(head)   # a plain note (where to go, which repos to select)
                continue
            if not clipboard(body[0] + "\n"):
                raise core.Fail("no clipboard tool (clip.exe, pbcopy, wl-copy, xclip): `dc web-env` prints it")
            input(f"copied: {head[:-1]}. Paste it into the environment, then Enter ")
    except EOFError:
        pass
    finally:
        clipboard("")   # the key and tokens do not stay on the clipboard (Ctrl+C too)
    if core.WIN:
        core.say("a clipboard history (Win+V) may still hold the key: clear it there if it is on")


def env_text() -> str:
    o = core.owner()
    sha = core.head_sha(core.ROOT)
    pushed = core.git("merge-base", "--is-ancestor", "HEAD", "origin/main", cwd=core.ROOT, check=False)
    if not sha or pushed.returncode != 0:
        raise core.Fail("push devcloud first: the setup script pins this checkout's commit")
    def token(path: str, what: str, link: str, repos: str, check: str) -> str:
        try:
            got = core.read(path).decode().strip()
        except OSError:
            got = ""
        return got or ask_token(path, link, repos, check) or f"({what}; make it at {link})"
    sp = specs(o)
    tok = token(core.WEB_TOKEN, f"put it in {core.WEB_TOKEN}: fine-grained, the project repos and "
                "devcloud; Contents read, Actions and Secrets read/write", *sp["web"][1:])
    stok = token(core.STATE_TOKEN, f"put it in {core.STATE_TOKEN}: fine-grained, only "
                 f"{core.state_repo()}; Contents read/write", *sp["state"][1:])
    teams, repos = [], []
    for inst in core.joined():   # its key and a token for its state repo only
        try:
            tkey = next((s.strip() for s in core.read(inst.key).decode().splitlines()
                         if s.startswith("AGE-SECRET-KEY-")), "")
        except OSError:
            continue
        spath = os.path.join(inst.dir, "state-token")
        teams += [f"{inst.key_env}={tkey}",
                  f"{inst.token_env}=" + token(
                      spath, f"put it in {spath}: fine-grained, owner {inst.team}, only {inst.repo}; "
                      "Contents read/write",
                      token_link(f"devcloud {inst.team} state", inst.team,
                                 f"devcloud web sessions: {inst.repo}", contents="write"),
                      inst.repo, lambda t, r=inst.repo: can_push(t, r))]
        repos.append(inst.repo)
    core.ensure_state()
    core.ensure_signer()
    core.vouch_self()
    signer = core.signer_pub()
    if not signer:
        core.say(f"warning: no PC signing key here, so no {core.SIGNER_ENV}: web sessions will not "
                 "take code from the state repo nor update devcloud (`dc setup` makes the key, "
                 "`dc key join` brings it from your other PC)")
    setup = " ".join(["~/devcloud/dc setup --web", *(f"--prep {shlex.quote(p)}" for p in preps())])
    # the secret line alone: the key file's comment lines would not fit a one-line variable
    key = next((s.strip() for s in core.read(core.KEY).decode().splitlines()
                if s.startswith("AGE-SECRET-KEY-")), "")
    lines = [
        "claude.ai > Claude Code > environments > new (name: devcloud). Connect GitHub to this account first.",
        "",
        "Environment variables:",
        f"DC_AGE_KEY={key}",
        f"DC_GH_TOKEN={tok}",
        f"DC_GH_STATE_TOKEN={stok}",
        *([f"{core.SIGNER_ENV}={signer}"] if signer else []),
        *teams,
        "",
        "Setup script:",
        "#!/bin/sh",
        # the image runs this commit, not whatever the devcloud repo holds (the GitHub token alone
        # can push there); sessions then move on only to commits a PC vouched for (web-boot.sh)
        f"git clone -q https://github.com/{o}/devcloud ~/devcloud 2>/dev/null; "
        f"git -C ~/devcloud fetch -q origin main && git -C ~/devcloud checkout -q --detach {sha} || exit 1",
        setup,
        "",
        "Network access: custom, allowed domains:",
        *ALLOW,
        "",
        f"Start every session with the project AND {o}/devcloud-state selected"
        + (f" (a team project: also {', '.join(repos)})." if repos else "."),
    ]
    return "\n".join(lines) + "\n"
