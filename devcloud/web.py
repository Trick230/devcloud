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
import sys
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


def ask_token(path: str, link: str, repos: str, check) -> str | None:
    """A missing token, pasted in after its pre-filled page (interactive only) and checked
    (check(tok) -> None, or why not) before it is kept in path. The prompt never goes to
    stdout, which may be redirected (dc web-env > file)."""
    if not sys.stdin.isatty():
        return None
    core.say(f"no {os.path.basename(path)} yet. Open {link}\n  choose 'Only select repositories': "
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
    tok = token(core.WEB_TOKEN, f"put it in {core.WEB_TOKEN}: fine-grained, the project repos and "
                "devcloud; Contents read, Actions and Secrets read/write",
                token_link("devcloud web", o, "devcloud web sessions: projects and devcloud",
                           contents="read", actions="write", secrets="write"),
                f"{o}/devcloud and your projects", lambda t: can_set_secrets(t, f"{o}/devcloud"))
    stok = token(core.STATE_TOKEN, f"put it in {core.STATE_TOKEN}: fine-grained, only "
                 f"{core.state_repo()}; Contents read/write",
                 token_link("devcloud state", o, "devcloud web sessions: the state repo",
                            contents="write"),
                 core.state_repo(), lambda t: can_push(t, core.state_repo()))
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
    core.vouch_self()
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
