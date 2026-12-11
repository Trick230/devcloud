"""Paths, the pinned tools (age, gh, rclone), GitHub auth and the private state repo.

Everything lives in .dc/ next to this repo: .dc/<platform>/ (uv, Python, tools), .dc/state
(a clone of <owner>/devcloud-state), .dc/age-key.txt (the one secret), .dc/gh-token and
.dc/sync.json (what was last synced, per machine). Standard library only.
"""
from __future__ import annotations

import calendar
import hashlib
import hmac
import io
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from functools import lru_cache

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WIN = os.name == "nt"
EXE = ".exe" if WIN else ""
OS = "windows" if WIN else "linux"


def platform_key() -> str:
    arch = platform.machine().lower()
    if WIN and "ARM64" in (os.environ.get("PROCESSOR_ARCHITECTURE", "") +
                           os.environ.get("PROCESSOR_ARCHITEW6432", "")).upper():
        arch = "arm64"
    return f"{OS}-{'arm64' if arch in ('arm64', 'aarch64') else 'x64'}"


PLAT = platform_key()
DC = os.path.join(ROOT, ".dc")
LOCAL = os.path.join(DC, PLAT)
BIN = os.path.join(LOCAL, "bin")
STATE = os.path.join(DC, "state")
KEY = os.path.join(DC, "age-key.txt")
TOKEN = os.path.join(DC, "gh-token")
# the web environment's tokens (dc web-env): projects without Contents write, state repo alone
WEB_TOKEN = os.path.join(DC, "gh-token-web")
STATE_TOKEN = os.path.join(DC, "gh-token-state")
SYNC = os.environ.get("DC_SYNC") or os.path.join(DC, "sync.json")   # DC_SYNC: tests
CI = bool(os.environ.get("GITHUB_ACTIONS"))
# a Claude Code web sandbox or a CI runner: its paths are not worth remembering
EPHEMERAL = CI or bool(os.environ.get("CLAUDE_CODE_REMOTE"))

GH = "https://github.com"
_AGE = f"{GH}/FiloSottile/age/releases/download/v1.3.2/age-v1.3.2"
_GH = f"{GH}/cli/cli/releases/download/v2.103.3/gh_2.103.3"
_RC = f"{GH}/rclone/rclone/releases/download/v1.76.0/rclone-v1.76.0"
TOOLS = {   # name: {platform: (url, sha256)}; each archive's members are found by base name
    "age": {
        "windows-x64": (f"{_AGE}-windows-amd64.zip", "f48d8f8f9ebe903ab5027ed067652f2cc1db94bc206976430133b905dcd8e8c7"),
        "windows-arm64": (f"{_AGE}-windows-arm64.zip", "fae351336c8d5f30f93cc3ccdec16d1ed7851d68cdd6656d41955cc31a447c9d"),
        "linux-x64": (f"{_AGE}-linux-amd64.tar.gz", "cbe24006683f8eb669266162894b9a522a1af52f2665fbc63a4bb032ed26ac10"),
        "linux-arm64": (f"{_AGE}-linux-arm64.tar.gz", "6b8dc4333c53a5a57c9e5834e3a48f92605d7154014cd07269ff3327db5d37f4"),
    },
    "gh": {
        "windows-x64": (f"{_GH}_windows_amd64.zip", "98d0cfa794721665d7973dd728c78aff7bd836d58f10f6d7a03568eccb0a22e0"),
        "windows-arm64": (f"{_GH}_windows_arm64.zip", "197211c98687d7770ac331fe8a3b6c198c389108c1536cdbedf659fe4703e484"),
        "linux-x64": (f"{_GH}_linux_amd64.tar.gz", "4c806978ffce1cec70853302a56d70ac6da4f19bae7adca4e1a8ab00633dd91d"),
        "linux-arm64": (f"{_GH}_linux_arm64.tar.gz", "ee32df2323c8847f5fac6cb6b4b69ca75828e9329a8f22f677021f7b3306ce63"),
    },
    "rclone": {
        "windows-x64": (f"{_RC}-windows-amd64.zip", "8b4fd2737ade4e70c057ef4a49deb7cffe94b0fb9d7587c189d149823f21a1dc"),
        "windows-arm64": (f"{_RC}-windows-arm64.zip", "c406c8a69a5a408e50624aa990fbb0a6266b3a4e83782a94de3cb96f50f86f10"),
        "linux-x64": (f"{_RC}-linux-amd64.zip", "b00f00b3266c3764413afe599d3ec316f6f43b3e0ea8a0bc1d186d2133e46df7"),
        "linux-arm64": (f"{_RC}-linux-arm64.zip", "ee169016675e23a69d77240565133ff7dbc9b33d16fa8f7053d4af39f1eaeb78"),
    },
}
MEMBERS = {"age": ["age", "age-keygen"], "gh": ["gh"], "rclone": ["rclone"]}


class Fail(Exception):
    pass


class StateReset(Fail):
    """commit_state: the state was reset to the remote, so the change was not stored."""


def tty() -> bool:
    """Someone at a terminal to answer a prompt. On Windows a stdin of NUL (a hook, a job, a
    script's < /dev/null) also passes isatty(), and getpass reads the console anyway: the
    console mode call fails on NUL."""
    if not sys.stdin.isatty():
        return False
    if os.name != "nt":
        return True
    import ctypes
    import msvcrt
    mode = ctypes.c_ulong()
    handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    return bool(ctypes.windll.kernel32.GetConsoleMode(ctypes.c_void_p(handle), ctypes.byref(mode)))


def say(msg: str) -> None:
    print(f"dc: {msg}", file=sys.stderr, flush=True)


def home() -> str:
    """The user's home; DC_HOME replaces it (tests)."""
    return os.environ.get("DC_HOME") or os.path.expanduser("~")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_sha(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return sha(f.read())
    except OSError:
        return None


def read(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


@lru_cache(maxsize=None)
def _user_sid() -> str:
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "whoami.exe")
    r = subprocess.run([exe, "/user", "/fo", "csv", "/nh"], capture_output=True, text=True)
    sid = r.stdout.strip().rsplit(",", 1)[-1].strip().strip('"')
    if r.returncode != 0 or not sid.startswith("S-1-"):
        raise Fail(f"whoami /user: no SID ({r.stderr.strip()[-200:]})")
    return sid


def restrict(path: str) -> None:
    """Windows: only this user (and SYSTEM) may open path. A file under D:\\ otherwise inherits
    read for every local user and write for every signed-in one; chmod does nothing there."""
    if not WIN or not os.path.exists(path):
        return
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
    inh = "(OI)(CI)" if os.path.isdir(path) else ""   # a folder: what it holds inherits it
    r = subprocess.run([exe, path, "/inheritance:r", "/grant:r", f"*{_user_sid()}:{inh}F",
                        "/grant:r", f"*S-1-5-18:{inh}F"], capture_output=True, text=True)
    if r.returncode != 0:
        raise Fail(f"icacls {path}: {(r.stdout + r.stderr).strip()[-200:]}")


def private_files() -> list[str]:
    """The secrets dc keeps on this machine: age key, GitHub token, saved accounts, .env files."""
    files = [DC]   # the key, token, accounts and state repo inherit from it
    files += [os.path.join(p.root, ".env") for p in known_projects()]
    return [f for f in dict.fromkeys(files) if os.path.exists(f)]


SECRET_RE = re.compile(r"github_pat_[A-Za-z0-9_]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AGE-SECRET-KEY-[A-Z0-9]+"
                       r"|sk-[A-Za-z0-9_-]{20,}|ya29\.[A-Za-z0-9_-]{20,}|1//[A-Za-z0-9_-]{20,}"
                       r"|(?:as|ak)-[A-Za-z0-9]{16,}")
SECRET_NAME = re.compile(r"TOKEN|KEY|SECRET|PASS|AUTH|CRED", re.I)


def redact(text: str, values: list[str] | tuple[str, ...] = ()) -> str:
    """text without the given secret values (8+ characters) nor anything shaped like a token."""
    for v in sorted({v for v in values if len(v) >= 8}, key=len, reverse=True):
        text = text.replace(v, "***")
    return SECRET_RE.sub("***", text)


def secret_values(env_files: list[str] | tuple[str, ...] = ()) -> list[str]:
    """Values of this process's secret-named variables and of every KEY=VALUE in env_files."""
    vals = [v for k, v in os.environ.items() if SECRET_NAME.search(k)]
    for f in env_files:
        try:
            text = read(f).decode(errors="replace")
        except OSError:
            continue
        vals += [ln.split("=", 1)[1].strip().strip("'\"") for ln in text.splitlines()
                 if "=" in ln and not ln.lstrip().startswith("#")]
    return vals


def write(path: str, data: bytes, private: bool = False) -> None:
    """Writes a new file next to the old one and swaps it in: a reader that has the old one
    open (a running hook script, which sh reads as it runs) keeps reading the old content."""
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, f".{os.path.basename(path)}.dc-tmp")
    if os.path.exists(tmp):
        os.remove(tmp)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                           0o600 if private else 0o666), "wb") as f:
        if private:
            restrict(tmp)               # before a byte of the secret is in it
        f.write(data)
    if not WIN:
        mode = 0o600 if private else (os.stat(path).st_mode & 0o7777 if os.path.exists(path) else None)
        if mode is not None:
            os.chmod(tmp, mode)
    try:
        os.replace(tmp, path)
    except OSError:   # Windows refuses to replace a file another process holds open
        os.remove(tmp)
        if private:
            restrict(path)
        with open(path, "wb") as f:
            f.write(data)


# ---------------------------------------------------------------- tools

def tool(name: str) -> str:
    return os.path.join(BIN, name + EXE)


def fetch(url: str, digest: str) -> bytes:
    cache = os.path.join(LOCAL, "cache", "downloads", os.path.basename(url))
    if file_sha(cache) == digest:
        return read(cache)
    say(f"downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "devcloud-setup"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if sha(data) != digest:
        raise Fail(f"{url}: sha256 mismatch")
    write(cache, data)
    return data


def extract(data: bytes, url: str, names: list[str]) -> None:
    os.makedirs(BIN, exist_ok=True)
    want = {n + EXE for n in names}
    found = set()
    if url.endswith(".zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        for m in z.namelist():
            if os.path.basename(m) in want:
                write(os.path.join(BIN, os.path.basename(m)), z.read(m))
                found.add(os.path.basename(m))
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for m in t.getmembers():
                if m.isfile() and os.path.basename(m.name) in want:
                    write(os.path.join(BIN, os.path.basename(m.name)), t.extractfile(m).read())
                    found.add(os.path.basename(m.name))
    for n in found:
        if not WIN:
            os.chmod(os.path.join(BIN, n), 0o755)
    if found != want:
        raise Fail(f"{url}: missing {', '.join(sorted(want - found))}")


def setup_tools() -> None:
    for name, table in TOOLS.items():
        if all(os.path.isfile(tool(m)) for m in MEMBERS[name]):
            continue
        if PLAT not in table:
            raise Fail(f"no {name} for {PLAT}")
        url, digest = table[PLAT]
        extract(fetch(url, digest), url, MEMBERS[name])


def run(cmd: list[str], *, capture: bool = True, check: bool = True, input: bytes | None = None,
        env: dict | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, input=input, capture_output=capture, env=env, cwd=cwd,
                       stdin=None if input is not None else subprocess.DEVNULL)
    if check and r.returncode != 0:
        err = (r.stderr or b"").decode(errors="replace").strip() if capture else ""
        raise Fail(f"{os.path.basename(cmd[0])} {cmd[1] if len(cmd) > 1 else ''} failed "
                   f"({r.returncode}){': ' + err[-800:] if err else ''}")
    return r


def out(r: subprocess.CompletedProcess) -> str:
    return r.stdout.decode(errors="replace").strip()


# ---------------------------------------------------------------- GitHub

def gh_token() -> str | None:
    # DC_GH_TOKEN first: a web sandbox may reserve or clear the GitHub names
    t = os.environ.get("DC_GH_TOKEN") or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if t:
        return t
    try:
        return read(TOKEN).decode().strip() or None
    except OSError:
        return None


TOKEN_WARN = 14 * 86400     # warn this long before the GitHub token expires
TOKEN_CACHE = 86400         # ask GitHub at most once a day


def token_expiry(refresh: bool = False) -> float | None:
    """Expiry (epoch) of the GitHub token, None if it never expires or is unknown. GitHub
    sends it in a header on every authenticated call; cached in .dc/<plat>/gh-token-expiry
    (keyed by the token's hash) so a session start reads a file, and only refresh asks.
    None in a Claude Code web sandbox: its proxy swaps in its own short-lived GitHub token, so
    the header there is about that one; the PC warns for the tokens (its own expires first)."""
    if os.environ.get("CLAUDE_CODE_REMOTE"):
        return None
    t = gh_token()
    if not t:
        return None
    key = sha(t.encode())[:16]
    cache = os.path.join(LOCAL, "gh-token-expiry")
    try:
        k, exp, at = read(cache).decode().split()
        if k == key and (not refresh or time.time() - float(at) < TOKEN_CACHE):
            return float(exp) or None
    except (OSError, ValueError):
        if not refresh:
            return None
    exp = ask_expiry(t)
    if exp is None:
        return None
    write(cache, f"{key} {exp:.0f} {time.time():.0f}\n".encode())
    return exp or None


def ask_expiry(t: str) -> float | None:
    """Expiry (epoch) of the GitHub token t as GitHub says it: 0 when it never expires, None
    when GitHub could not be asked; a 401 (revoked or expired) counts as expired now."""
    req = urllib.request.Request("https://api.github.com/rate_limit", headers={
        "Authorization": f"Bearer {t}", "User-Agent": "devcloud"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            h = r.headers.get("github-authentication-token-expiration")
    except urllib.error.HTTPError as e:
        return time.time() if e.code == 401 else None
    except OSError:
        return None
    if h:   # "2027-02-24 12:00:00 UTC" (or +0000)
        return float(calendar.timegm(time.strptime(h[:19], "%Y-%m-%d %H:%M:%S")))
    return 0.0


WEB_EXPIRY = "web/token-expiry"   # in the personal state: "<variable> <epoch>" per web token (never a token)


def web_token_expiry() -> None:
    """On a PC, at most once per TOKEN_CACHE: asks GitHub when the web tokens kept here expire
    (the environments' variables hold the same ones) and stores the epochs in the personal
    state, where a web session reads them: its own proxy token says nothing about them."""
    if EPHEMERAL:
        return
    stamp = os.path.join(LOCAL, "web-token-expiry-at")
    try:
        if time.time() - float(read(stamp)) < TOKEN_CACHE:
            return
    except (OSError, ValueError):
        pass
    paths = {"DC_GH_TOKEN": WEB_TOKEN, "DC_GH_STATE_TOKEN": STATE_TOKEN}
    for team in sorted(os.listdir(TEAMS)) if os.path.isdir(TEAMS) else []:
        inst = Instance(team)
        paths[inst.token_env] = os.path.join(inst.dir, "state-token")
    mine = {}
    for name, path in sorted(paths.items()):
        try:
            t = read(path).decode().strip()
        except OSError:
            continue
        exp = ask_expiry(t) if t else 0.0
        if exp is None:
            return   # offline: asked again next time
        mine[name] = float(round(exp))   # whole seconds, as stored
    saved = INSTANCE
    try:
        use(PERSONAL)
        ensure_state()
        path = os.path.join(STATE, *WEB_EXPIRY.split("/"))
        try:
            old = read(path)
        except OSError:
            old = b""
        # another PC may hold other tokens, or a renewed one: only this PC's variables are updated,
        # and the later epoch wins (a token that never expires, 0, wins over any)
        merged = _expiry_lines(old)
        for name, exp in mine.items():
            if not exp:
                merged.pop(name, None)
            elif name not in merged or exp > merged[name]:
                merged[name] = exp
        data = "".join(f"{n} {e:.0f}\n" for n, e in sorted(merged.items())).encode()
        if merged != _expiry_lines(old):
            write(path, data)
            sigs = []
            try:
                sig = sign(WEB_EXPIRY, mac_key())
                sigs = [sig] if sig else []
            except Fail:
                pass
            commit_state("web token expiry", [WEB_EXPIRY, *sigs])
        write(stamp, f"{time.time():.0f}\n".encode())
    finally:
        use(saved)


def _expiry_lines(data: bytes) -> dict[str, float]:
    """{variable: epoch} of a web/token-expiry file (anything malformed or non-finite skipped)."""
    out = {}
    for line in data.decode(errors="replace").splitlines():
        name, _, exp = line.partition(" ")
        try:
            v = float(exp)
        except ValueError:
            continue
        if re.fullmatch(r"DC_GH_[A-Z0-9_]+", name) and math.isfinite(v) and v > 0:
            out[name] = v
    return out


def web_token_warnings(now: float) -> list[str]:
    """One line per web token that expires within TOKEN_WARN (or has), from the personal
    state's copy of the epochs (a PC and a web session both read it)."""
    try:
        text = read(os.path.join(PERSONAL.state, *WEB_EXPIRY.split("/"))).decode()
    except (OSError, UnicodeDecodeError):
        return []
    msgs = []
    for name, exp in _expiry_lines(text.encode()).items():
        left = exp - now
        if left > TOKEN_WARN:
            continue
        days = int(left // 86400)
        fix = ("`dc token web`" if name == "DC_GH_TOKEN" else "`dc token state`" if name == "DC_GH_STATE_TOKEN"
               else "`dc team token`")
        state = "has expired" if days < 0 else f"expires in {days} day(s)"
        msgs.append(f"{name} {state}: on the PC run {fix}, then paste it into this environment's "
                    "variables (`dc web-env --copy`)")
    return msgs


def whoami() -> str:
    """This machine's GitHub login (lower case): a team's sessions and hand-offs are per member.
    Cached in .dc/gh-login (keyed by the token's hash; handoff.sh reads it too)."""
    t = gh_token() or os.environ.get("GH_TOKEN", "")
    key = sha(t.encode())[:16] if t else "-"
    cache = os.path.join(DC, "gh-login")
    try:
        k, name = read(cache).decode().split()
        if k == key:
            return name
    except (OSError, ValueError):
        pass
    r = gh("api", "user", "-q", ".login", check=False)
    name = out(r).lower() if r.returncode == 0 else ""
    if not ORG_RE.fullmatch(name):
        raise Fail("could not tell this machine's GitHub login (dc login)")
    try:
        write(cache, f"{key} {name}\n".encode())
    except OSError:   # another hook writing it at the same moment
        pass
    return name


def token_warning(exp: float | None, now: float) -> str | None:
    if exp is None or exp - now > TOKEN_WARN:
        return None
    days = int((exp - now) // 86400)
    when = time.strftime("%Y-%m-%d", time.gmtime(exp))
    state = f"expired on {when}" if days < 0 else f"expires in {days} day(s) ({when})"
    return (f"GitHub token {state}: `dc token` makes a new one (pre-filled page); the web "
            "environments' ones: `dc token web` and `dc token state`")


def gh_env(state: bool = False) -> dict:
    """state: talking to the state repo, which a web session reaches with its own token
    (DC_GH_STATE_TOKEN), so DC_GH_TOKEN there needs no Contents write on any repo."""
    env = dict(os.environ, GH_CONFIG_DIR=os.path.join(DC, "gh"), GH_PROMPT_DISABLED="1",
               NO_COLOR="1", GIT_TERMINAL_PROMPT="0")
    t = (os.environ.get(INSTANCE.token_env) if state else None) or INSTANCE.gh_token() or gh_token()
    if t:
        env["GH_TOKEN"] = t
    return env


def gh(*args: str, capture: bool = True, check: bool = True, input: bytes | None = None,
       cwd: str | None = None) -> subprocess.CompletedProcess:
    return run([tool("gh"), *args], capture=capture, check=check, input=input, env=gh_env(), cwd=cwd)


def login() -> bool:
    """Takes the token of a system gh if there is one, else signs in through the browser
    (True: that browser token, which reaches every repo of the account)."""
    sys_gh = shutil.which("gh")
    if sys_gh and os.path.abspath(sys_gh) != os.path.abspath(tool("gh")):
        r = run([sys_gh, "auth", "token"], check=False)
        if r.returncode == 0 and out(r):
            write(TOKEN, out(r).encode() + b"\n", private=True)
            say("GitHub token taken from the system gh")
            return False
    env = dict(gh_env(), GH_PROMPT_DISABLED="")
    env.pop("GH_TOKEN", None)
    subprocess.run([tool("gh"), "auth", "login", "--hostname", "github.com", "--git-protocol",
                    "https", "--web", "--insecure-storage", "--scopes", "repo,workflow"], env=env, check=True)
    t = out(run([tool("gh"), "auth", "token"], env=env))
    write(TOKEN, t.encode() + b"\n", private=True)
    return True


def logout() -> None:
    """Drops the browser sign-in's token from dc's own gh config (gh would fall back to it
    whenever .dc/gh-token is missing)."""
    env = dict(gh_env())
    env.pop("GH_TOKEN", None)
    run([tool("gh"), "auth", "logout", "--hostname", "github.com"], env=env, check=False)


GIT_HELPER = '!f() { echo username=x-access-token; echo "password=$GH_TOKEN"; }; f'


def git(*args: str, cwd: str | None = None, capture: bool = True, check: bool = True,
        input: bytes | None = None) -> subprocess.CompletedProcess:
    """git with the devcloud token as credentials (never written into a remote URL)."""
    state = cwd == STATE or STATE in args
    # the state repo's files are signed byte for byte: a system core.autocrlf=true (Git for
    # Windows) would check out another machine's LF file as CRLF and void its signature
    eol = ["-c", "core.autocrlf=false", "-c", "core.symlinks=false"] if state else []
    # and a link someone committed there stays a plain file: never read or written through
    return run(["git", *eol, "-c", "credential.helper=", "-c", f"credential.{GH}.helper={GIT_HELPER}", *args],
               cwd=cwd, capture=capture, check=check, input=input, env=gh_env(state))


def owner() -> str:
    o = os.environ.get("DC_OWNER")
    if o:
        return o
    r = run(["git", "-C", ROOT, "remote", "get-url", "origin"], check=False)
    m = re.search(r"github\.com[:/]([^/]+)/", out(r)) if r.returncode == 0 else None
    if not m:
        raise Fail("set DC_OWNER (no GitHub origin for devcloud)")
    return m.group(1)


def own_fork(ask) -> None:
    """A clone of someone else's devcloud would put the state repo, the jobs' workflow and the
    vouches under their account: offers a fork of it (ask(question) -> bool), fetches it, turns
    its Actions on (jobs call its run.yml) and only then points origin at it (the old origin
    becomes upstream), so a run cut short does all of it again."""
    if os.environ.get("DC_OWNER"):
        return
    url = out(run(["git", "-C", ROOT, "remote", "get-url", "origin"], check=False))
    m = re.search(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$", url)
    if not m:
        return
    me = whoami()
    src = f"{m.group(1)}/{m.group(2)}"
    if m.group(1).lower() == me or out(gh("api", f"repos/{src}", "-q", ".permissions.admin",
                                          check=False)) == "true":
        return   # one's own, or an organisation's one runs (devcloud is named after its owner)
    by_hand = (f'fork it on GitHub as {me}/devcloud, then `git -C "{ROOT}" remote set-url origin '
               f"{GH}/{me}/devcloud.git` (or set DC_OWNER to the owner devcloud works for)")
    say(f"this devcloud is a clone of {src}: your state, jobs and vouches belong in your own fork")
    if not ask(f"fork {src} to {me}/devcloud and use it?"):
        raise Fail(by_hand)
    # GitHub answers with the fork it made, or the one of this network the account has already;
    # everything else (jobs, web sessions) looks for <owner>/devcloud
    r = gh("api", "-X", "POST", f"repos/{src}/forks", "-f", "name=devcloud", "-q", ".full_name", check=False)
    fork = out(r)
    if r.returncode != 0 or fork.lower() != f"{me}/devcloud":
        err = (r.stderr or b"").decode(errors="replace").strip()[-200:]
        raise Fail(f"GitHub did not make {me}/devcloud ({fork or err or 'no answer'}; a fine-grained "
                   f"token cannot fork, and an existing fork keeps its name): {by_hand}")
    end = time.time() + 180
    while not out(git("ls-remote", "-q", f"{GH}/{fork}.git", "HEAD", check=False)):   # copied yet
        if time.time() > end:
            raise Fail(f"{fork} is not ready yet: `dc setup` again in a minute")
        time.sleep(3)
    # the fork's own branches, not the upstream ones origin/* held (dc init checks HEAD in them)
    git("-C", ROOT, "fetch", "-q", "--prune", f"{GH}/{fork}.git", "+refs/heads/*:refs/remotes/origin/*")
    r = gh("api", "-X", "PUT", f"repos/{fork}/actions/permissions", "-F", "enabled=true",
           "-f", "allowed_actions=all", check=False)
    ssh = url.startswith("git@")   # the user's own git push keeps its credentials
    run(["git", "-C", ROOT, "remote", "set-url", "origin", f"git@github.com:{fork}.git" if ssh else f"{GH}/{fork}.git"])
    if run(["git", "-C", ROOT, "remote", "get-url", "upstream"], check=False).returncode != 0:
        run(["git", "-C", ROOT, "remote", "add", "upstream", url])
    say(f"devcloud now uses {fork} (upstream: {src}). If its Actions page says workflows are "
        f"off on this fork, turn them on there: {GH}/{fork}/actions"
        + ("" if r.returncode == 0 else " (dc could not set its Actions permissions)"))


def state_repo() -> str:
    return INSTANCE.repo if INSTANCE.team else f"{owner()}/devcloud-state"


# ---------------------------------------------------------------- state instances

# A project's state lives in one instance: the personal one (.dc/state, .dc/age-key.txt, the
# default) or a team's (<org>/devcloud-state in .dc/teams/<org>/, with the team's own key),
# named by the project's versioned .devcloud.json and confirmed by a local binding that only
# `dc team bind` writes: a .devcloud.json a pull brings in cannot move a project by itself.
TEAMS = os.path.join(DC, "teams")
PROJECT_FILE = ".devcloud.json"
ORG_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?")   # a GitHub login, lower case (fullmatch)


class Instance:
    def __init__(self, team: str | None = None, base: str | None = None):
        team = team.lower() if team else None   # GitHub names ignore case, Windows paths too
        self.team = team              # the organisation, None for the personal instance
        d = base or (os.path.join(TEAMS, team) if team else DC)
        self.dir = d
        self.state = os.path.join(d, "state")
        self.key = os.path.join(d, "age-key.txt")
        self.sync = os.path.join(d, "sync.json") if team or base else SYNC   # base: a test's own dir
        self.lock = os.path.join(d, "state.lock")
        self.repo = f"{team}/devcloud-state" if team else ""
        # the environment variables that stand in for the key file and the state repo's token
        suffix = "_" + team.upper().replace("-", "_") if team else ""
        self.key_env = f"DC_TEAM_KEY{suffix}" if team else "DC_AGE_KEY"
        self.token_env = f"DC_GH_STATE_TOKEN{suffix}"
        self.gh_env = f"DC_GH_TOKEN{suffix}" if team else ""
        self.token = os.path.join(d, "gh-token") if team else ""

    def gh_token(self) -> str | None:
        """A team's own GitHub token (a fine-grained one covers a single owner: the
        organisation's repos need theirs); None for the personal instance or without one."""
        if not self.team:
            return None
        try:
            return os.environ.get(self.gh_env) or read(self.token).decode().strip() or None
        except OSError:
            return None

    def bindings(self) -> dict[str, str]:
        """{repo (owner/name, lower case): its path here} of what `dc team bind` tied to this
        team on this machine (the paths stay here: the team's state never holds them)."""
        try:
            d = json.loads(read(os.path.join(self.dir, "bound.json")))
        except (OSError, ValueError):
            return {}
        if isinstance(d, list):
            d = {r: "" for r in d}
        return {str(r).lower(): str(v) for r, v in d.items()} if isinstance(d, dict) else {}

    def bound(self) -> list[str]:
        return sorted(self.bindings())

    def bind(self, repo: str, path: str = "", on: bool = True) -> None:
        d = self.bindings()
        if on:
            d[repo.lower()] = path
        else:
            d.pop(repo.lower(), None)
        write(os.path.join(self.dir, "bound.json"), json.dumps(d, indent=1, sort_keys=True).encode())


PERSONAL = Instance()
INSTANCE = PERSONAL


def check_org(org: str) -> str:
    if not ORG_RE.fullmatch((org or "").lower()):
        raise Fail(f"{org!r} is not a GitHub organisation name")
    return org.lower()


def joined() -> list[Instance]:
    """The team instances this machine joined (their state repo is cloned here)."""
    try:
        names = sorted(os.listdir(TEAMS))
    except OSError:
        return []
    return [Instance(n) for n in names if ORG_RE.fullmatch(n) and os.path.isdir(os.path.join(TEAMS, n, "state"))]


def declared_team(root: str) -> str | None:
    """The team a project's .devcloud.json names ({"state": "<org>/devcloud-state"}), None
    without the file; Fail on anything else in it."""
    path = os.path.join(root, PROJECT_FILE)
    if not os.path.isfile(path):
        return None
    try:
        state = json.loads(read(path)).get("state")
    except (OSError, ValueError, AttributeError):
        raise Fail(f"{path}: not a JSON object") from None
    org, _, name = state.partition("/") if isinstance(state, str) else ("", "", "")
    if name != "devcloud-state" or not ORG_RE.fullmatch(org.lower()):
        raise Fail(f'{path}: "state" must be "<org>/devcloud-state" (it is {state!r})')
    return org.lower()


def instance_for(p: "Project | None") -> Instance:
    """The project's state instance. A repo owned by an organisation whose team this machine
    joined: that team, by itself (only its members can make the org's repos). Else, without a
    .devcloud.json: personal, unless a team bound the repo here (then the file was removed:
    stop rather than sync its memory into the personal state). With one: that team, which this
    machine must have joined, and bound the repo to unless the org owns it. A web sandbox
    (nothing lasting to join or bind) uses a team for the org's own repos when its environment
    holds the team's key (DC_TEAM_KEY_<ORG>): the user put it there, and ensure_key still
    checks it is the state repo's single recipient."""
    if p is None:
        return PERSONAL
    org = declared_team(p.root)
    repo = (p.repo or "").lower()
    owner = repo.partition("/")[0]
    web = bool(os.environ.get("CLAUDE_CODE_REMOTE")) and not CI
    if org is None and owner and ORG_RE.fullmatch(owner):
        mine = Instance(owner)
        if not web and os.path.isfile(os.path.join(mine.dir, "left")):
            raise Fail(f"{p.name} belongs to {owner}, whose team this machine left: its memory stays "
                       f"out of the personal state (delete {mine.dir} to make {owner}'s repos personal)")
        if (os.environ.get(mine.key_env, "").strip() if web
                else os.path.isdir(os.path.join(mine.state, ".git")) and os.path.isfile(mine.key)):
            org = owner
    if org is None:
        teams = [i.team for i in joined() if repo and repo in i.bound() and owner != i.team]
        if teams:
            raise Fail(f"{p.name} is bound to the team {teams[0]} here but has no {PROJECT_FILE}: "
                       f"restore it, or `dc team unbind {teams[0]}` to make it personal again")
        return PERSONAL
    inst = Instance(org)
    if web:
        if not os.environ.get(inst.key_env, "").strip():
            raise Fail(f"{p.name}'s {PROJECT_FILE} names the team {org}: set {inst.key_env} (and "
                       f"{inst.token_env}) in this web environment (`dc web-env` on a member's PC)")
        if owner != org:   # nothing here to bind: only the org's own repos
            raise Fail(f"{p.name}'s {PROJECT_FILE} names the team {org}, but {repo or 'its repo'} "
                       f"is not {org}'s: a web session uses a team only for the team's repos")
        return inst
    if not os.path.isdir(os.path.join(inst.state, ".git")):
        raise Fail(f"{p.name}'s {PROJECT_FILE} names the team {org}, which this machine has not "
                   f"joined (`dc team join {org}`, if you are a member)")
    if owner != org and (not repo or repo not in inst.bound()):
        raise Fail(f"{p.name}'s {PROJECT_FILE} names the team {org}, but it is not bound here: "
                   f"if that is right, `dc team bind {org}` in the project")
    return inst


def use(inst: Instance) -> None:
    """Points the state paths of this process (STATE, KEY, SYNC) at an instance."""
    global INSTANCE, STATE, KEY, SYNC
    INSTANCE, STATE, KEY, SYNC = inst, inst.state, inst.key, inst.sync


# ---------------------------------------------------------------- state repo

STATE_README = b"""# devcloud-state

Private state of [devcloud](https://github.com/%s/devcloud): `secrets/` (age-encrypted
.env files), `drive/` (manifests of the files kept in Google Drive), `claude/` (agent
configuration and memory), `projects.json`. Written by `dc`; do not edit by hand.
"""


_LOCKED: set[str] = set()   # the instances' lock files this process holds


def _alive(pid_text: bytes) -> bool:
    """Whether the process that wrote a lock still runs (unreadable or unknown: assume it does)."""
    try:
        pid = int(pid_text.strip())
    except ValueError:
        return True
    if os.name == "nt":   # os.kill(pid, 0) would send CTRL_C here, not probe
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5   # access denied: it exists
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return not ok or code.value == 259        # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_state(wait: float = 180, stale: float = 600) -> None:
    """One dc process at a time on the state repo, held until exit: two at once (a hook's
    `dc report push` and the Stop hook's `dc claude push`) run `git pull --rebase` together and
    break it on the shared FETCH_HEAD ("Cannot rebase onto multiple branches")."""
    lock = INSTANCE.lock
    if lock in _LOCKED:
        return
    import atexit
    import time
    os.makedirs(INSTANCE.dir, exist_ok=True)
    end = time.time() + wait
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock) > stale or not _alive(read(lock)):   # a killed dc left it
                    os.remove(lock)
                    continue
            except OSError:
                continue
            if time.time() > end:
                raise Fail(f"the state repo is busy ({lock}; delete it if no dc is running)")
            time.sleep(0.5)
    _LOCKED.add(lock)
    atexit.register(unlock_state, lock)


def unlock_state(lock: str | None = None) -> None:
    """Lets go of the state lock before a long wait (it is taken again by the next ensure_state)."""
    lock = lock or INSTANCE.lock
    if lock in _LOCKED:
        _LOCKED.discard(lock)
        try:
            os.remove(lock)
        except OSError:
            pass


BACKUP_REF = ""   # the last refs/dc-backup/... pull_state made (named in the Fail of a refused repair)


def pull_state() -> set[str] | None:
    """Rebase this machine's state commits onto the remote. On a conflict the local version wins
    (-X theirs, in a rebase: the commit being replayed): the state's files are rewritten whole
    and claude push has already merged them. A rebase that stopped on a conflict anyway is
    repaired: the local state is backed up (refs/dc-backup/..., a stash) and reset to the
    remote, and the files of the commits lost are re-stored by the next claude push. Returns
    those files (None when the pull worked). Any other failure (network, auth) only aborts and
    raises Fail: nothing is thrown away because a remote could not be reached."""
    global BACKUP_REF
    r = git("pull", "-q", "--rebase", "--autostash", "-X", "theirs", cwd=STATE, check=False)
    if r.returncode == 0:
        return None
    stopped = any(os.path.isdir(os.path.join(STATE, ".git", d)) for d in ("rebase-merge", "rebase-apply"))
    if stopped:
        git("rebase", "--abort", cwd=STATE, check=False)
    full = ((r.stdout or b"") + (r.stderr or b"")).decode(errors="replace")
    err = (r.stderr or b"").decode(errors="replace").strip()[-600:]
    if not (stopped or "CONFLICT" in full or "would be overwritten" in full):
        raise Fail(f"git pull --rebase failed in {STATE}: {err}")
    if git("rev-parse", "-q", "--verify", "@{u}", cwd=STATE, check=False).returncode != 0:
        raise Fail(f"git pull --rebase failed in {STATE} (no upstream): {err}")
    if git("fetch", "-q", cwd=STATE, check=False).returncode != 0:   # before anything is touched
        raise Fail(f"git pull --rebase failed in {STATE} and fetch too: {err}")
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    if git("status", "--porcelain", cwd=STATE, check=False).stdout.strip():
        git("stash", "push", "--include-untracked", "-m", f"dc backup {ts}", cwd=STATE, check=False)
    git("update-ref", f"refs/dc-backup/{ts}", "HEAD", cwd=STATE, check=False)
    BACKUP_REF = f"refs/dc-backup/{ts}"
    lost = {f for f in out(git("log", "--name-only", "--format=", "@{u}..HEAD", cwd=STATE,
                                check=False)).splitlines() if f}
    reset = git("reset", "-q", "--hard", "@{u}", cwd=STATE, check=False)
    if reset.returncode != 0:
        raise Fail(f"git pull --rebase failed in {STATE}, reset too: "
                   f"{(reset.stderr or b'').decode(errors='replace').strip()[-300:]}")
    sync = load_sync()
    for rel in [f for f in lost if f in sync]:
        # the stored file is now the remote's: as the base, the local copy reads as a change
        # to store (take_local), not as a conflict
        sha_ = file_sha(os.path.join(STATE, *rel.split("/")))
        if sha_ is None:
            sync.pop(rel, None)
        else:
            sync[rel] = sha_
    save_sync(sync)
    say(f"state repo could not be rebased: reset to the remote, the old state is in "
        f"{BACKUP_REF} (and a stash) in {STATE}")
    return lost


def ensure_state() -> None:
    lock_state()
    if os.path.isdir(os.path.join(STATE, ".git")):
        pull_state()
        return
    if not gh_env(True).get("GH_TOKEN"):
        # without a token "repo view" fails for an existing private repo too
        raise Fail("no GitHub token: set DC_GH_TOKEN or run dc setup")
    repo = state_repo()
    url = f"{GH}/{repo}.git"
    if INSTANCE.team:   # a team's state repo is made by `dc team init`, never on the way
        git("clone", "-q", url, STATE)
        return
    if git("ls-remote", "-q", url, "HEAD", check=False).returncode != 0:
        # create only when GitHub says it does not exist: a web sandbox's proxy also refuses
        # repos the session was not given (HTTP 403), and that must not look like "missing"
        r = gh("repo", "view", repo, "--json", "name", check=False)
        err = (r.stderr or b"").decode(errors="replace")
        if r.returncode == 0 or "Could not resolve to a Repository" not in err:
            raise Fail(f"cannot reach {repo} (in a Claude Code web session, add it to the "
                       f"session's repositories){': ' + err.strip()[-400:] if err.strip() else ''}")
        say(f"creating the private repo {repo}")
        gh("repo", "create", repo, "--private", "--description", "devcloud private state")
    git("clone", "-q", url, STATE)
    if not os.path.isfile(os.path.join(STATE, "README.md")):
        write(os.path.join(STATE, "README.md"), STATE_README % owner().encode())   # personal only
        git("checkout", "-q", "-B", "main", cwd=STATE)
        commit_state("init", ["README.md"])


def commit_state(msg: str, paths: list[str], repair: bool = False) -> set[str] | None:
    """Commits and pushes paths. When pull_state has to reset the state to the remote, nothing
    is pushed: with repair (claude push, which stores its files again) the files of the commits
    lost are returned, otherwise it is a Fail (the caller's change is gone from the state)."""
    if paths:   # none when only removals are staged (git rm)
        git("add", "--", *paths, cwd=STATE)
    upstream = git("rev-parse", "-q", "--verify", "@{u}", cwd=STATE, check=False).returncode == 0
    if git("diff", "--cached", "--quiet", cwd=STATE, check=False).returncode == 0:
        # nothing new, but commits an earlier failed push left behind still go out
        ahead = upstream and git("rev-list", "--count", "@{u}..HEAD", cwd=STATE,
                                 check=False).stdout.strip() not in (b"", b"0")
        if not ahead:
            return
    else:
        git("-c", "user.name=devcloud", "-c", "user.email=devcloud@users.noreply.github.com",
            "-c", "commit.gpgsign=false", "commit", "-q", "-m", msg, cwd=STATE)
    if upstream:
        # another machine may push in between (two sessions, a hook): pull again and retry
        for attempt in range(3):
            lost = pull_state()
            if lost is not None:
                # repaired: the commit being pushed is gone (backed up); claude push stores the
                # files again, their sync entries having been reset by pull_state
                if repair:
                    return lost
                raise StateReset(f"the state repo was reset to the remote and '{msg}' is not stored "
                           f"(the old state is in {BACKUP_REF}); run the command again")
            r = git("push", "-q", cwd=STATE, check=attempt == 2)
            if r.returncode == 0:
                break
            time.sleep(1 + attempt)
    else:
        git("push", "-q", "-u", "origin", "HEAD:main", cwd=STATE)


def load_sync() -> dict:
    try:
        return json.loads(read(SYNC))
    except (OSError, ValueError):
        return {}


def save_sync(d: dict) -> None:
    write(SYNC, json.dumps(d, indent=1, sort_keys=True).encode())


def decide(local: str | None, base: str | None, state: str | None) -> str:
    """Three-way choice for one synced file from its hashes: local now, at the last sync,
    in the state repo now. Returns same, take_state, take_local or conflict."""
    if local == state:
        return "same"
    if state is None or state == base:
        return "take_local" if local is not None else "same"
    if local is None or local == base:
        return "take_state"
    return "conflict"


# ---------------------------------------------------------------- encryption

def recipients() -> str:
    return os.path.join(STATE, "recipients.txt")


def recipient_keys() -> list[str]:
    """The public keys in recipients.txt (comments and blank lines skipped)."""
    try:
        text = read(recipients()).decode()
    except OSError:
        return []
    return [s.strip() for s in text.splitlines() if s.strip() and not s.lstrip().startswith("#")]


def only_recipient(keys: list[str], pub: str | None = None) -> str:
    """The single recipient, or Fail: anyone who can write the state repo could otherwise add
    a key of their own and receive every secret stored after that."""
    if len(keys) != 1:
        raise Fail(f"recipients.txt in the state repo must hold exactly one key (it has {len(keys)}): "
                   "check its history, someone may have added one")
    if pub is not None and keys[0] != pub:
        raise Fail(f"{KEY} does not match the state repo's recipients.txt (key rotated? copy "
                   "the new one: `dc key` on the machine that rotated it)")
    return keys[0]


def ensure_key() -> None:
    env_key = os.environ.get(INSTANCE.key_env, "").strip()
    have_rec = os.path.isfile(recipients())
    if INSTANCE.team and not have_rec:   # `dc team init` writes it; a joiner never adopts its own key
        raise Fail(f"{INSTANCE.repo} has no recipients.txt: not made by `dc team init`")
    if env_key and (not os.path.isfile(KEY) or env_key not in read(KEY).decode()):
        # the environment replaces a key file only when the state repo takes its key (a restored
        # web VM after a rotation), never a newer key with a stale variable
        env_pub = out(run([tool("age-keygen"), "-y"], input=env_key.encode() + b"\n", check=False))
        if not os.path.isfile(KEY) or (have_rec and env_pub and recipient_keys() == [env_pub]):
            write(KEY, env_key.encode() + b"\n", private=True)
    if os.path.isfile(KEY):
        pub = out(run([tool("age-keygen"), "-y", KEY]))
        if have_rec:
            only_recipient(recipient_keys(), pub)
        else:
            write(recipients(), pub.encode() + b"\n")
            commit_state("age recipient", ["recipients.txt"])
        return
    if have_rec:
        raise Fail(f"no age key on this machine: `dc key join` gets it from another one of yours "
                   f"(or copy {KEY} there, `dc key` prints it) "
                   f"or set {INSTANCE.key_env}")
    if INSTANCE.team:   # the team's key comes from `dc team init` or a member, never from here
        raise Fail(f"no key for the team {INSTANCE.team}: `dc team join {INSTANCE.team}`")
    say(f"new age key in {KEY}: keep a copy somewhere safe (`dc key` prints it)")
    os.makedirs(DC, exist_ok=True)
    restrict(DC)                 # the new key inherits this user's ACL from the first byte
    run([tool("age-keygen"), "-o", KEY])
    if not WIN:
        os.chmod(KEY, 0o600)
    write(recipients(), out(run([tool("age-keygen"), "-y", KEY])).encode() + b"\n")
    commit_state("age recipient", ["recipients.txt"])


def rotate_key() -> list[str]:
    """A new age key: every .age file of the state repo decrypted with the old one (all before
    anything changes), re-encrypted to the new one, recipients.txt replaced, one commit. The old
    key stays as age-key.old.txt until the push went through. Returns the re-encrypted paths."""
    if os.environ.get(INSTANCE.key_env) or EPHEMERAL:
        raise Fail(f"rotate on a lasting machine with the key file (not where {INSTANCE.key_env} sets it)")
    ensure_state()
    ensure_key()
    rels = [f for f in out(git("ls-files", "*.age", cwd=STATE)).splitlines()
            if f and not f.startswith(("invites/", "requests/", "devices/"))]
    for f in out(git("ls-files", "invites", "devices/*.age", cwd=STATE)).splitlines():   # the old key
        if f:
            os.remove(os.path.join(STATE, f))
    plain = {f: decrypt(read(os.path.join(STATE, f))) for f in rels}
    old_mac = mac_key()
    vouched = [f for f in out(git("ls-files", cwd=STATE)).splitlines() if f and signed(f, old_mac)]
    new, old = KEY + ".new", os.path.join(INSTANCE.dir, "age-key.old.txt")
    if os.path.exists(new) or os.path.exists(old):
        raise Fail(f"{new} or {old} left by an unfinished rotation: check which key opens the "
                   "state repo's files before removing either")
    run([tool("age-keygen"), "-o", new])
    restrict(new)
    pub = out(run([tool("age-keygen"), "-y", new]))
    try:
        write(recipients(), pub.encode() + b"\n")
        for f, data in plain.items():
            write(os.path.join(STATE, f), encrypt(data))
        os.replace(KEY, old)
    except BaseException:
        # back to the old key's files: nothing half-rotated stays in the working tree
        git("checkout", "--", "recipients.txt", *rels, cwd=STATE, check=False)
        os.remove(new)
        raise
    os.replace(new, KEY)
    if not WIN:
        os.chmod(KEY, 0o600)
    new_mac = mac_key(KEY)
    sigs = [s for s in (sign(f, new_mac) for f in vouched) if s]
    inv = [d for d in ("invites", "devices") if os.path.isdir(os.path.join(STATE, d))]
    try:
        commit_state("age key rotated", ["recipients.txt", *rels, *sigs, *revouch(old_mac, new_mac), *inv])
    except StateReset:   # the state is back on the old key's files: so is the key
        os.replace(old, KEY)
        raise
    os.remove(old)
    return rels


SIGS = "sigs"   # sigs/<rel>.sig: a machine holding the age key stored <rel> as it is now


def mac_key(path: str | None = None) -> bytes:
    """A MAC key only holders of the age key can derive (the GitHub token is not enough, and
    age itself lets anyone with the public key encrypt)."""
    if path is None:
        ensure_key()
    secret = next((ln.strip() for ln in read(path or KEY).decode().splitlines()
                   if ln.strip().startswith("AGE-SECRET-KEY-")), "")
    if not secret:
        raise Fail(f"no secret key in {path or KEY}")
    return hashlib.sha256(b"devcloud signed state\0" + secret.encode()).digest()


def _sig_file(rel: str) -> str:
    return os.path.join(STATE, SIGS, *rel.split("/")) + ".sig"


def _mac(rel: str, digest: str, key: bytes) -> str:
    return hmac.new(key, f"{rel}\0{digest}".encode(), "sha256").hexdigest()


def signed(rel: str, key: bytes) -> bool:
    """The state file rel is as a machine holding the age key stored it."""
    digest = file_sha(os.path.join(STATE, *rel.split("/")))
    try:
        mac = read(_sig_file(rel)).decode().strip()
    except (OSError, UnicodeDecodeError):
        return False
    return (bool(digest) and re.fullmatch(r"[0-9a-f]{64}", mac) is not None
            and hmac.compare_digest(mac, _mac(rel, digest or "", key)))


def sign(rel: str, key: bytes) -> str | None:
    """Vouches for the state file rel as it is now; the signature's state path when it changed."""
    digest = file_sha(os.path.join(STATE, *rel.split("/")))
    if not digest or signed(rel, key):
        return None
    write(_sig_file(rel), _mac(rel, digest, key).encode() + b"\n")
    return f"{SIGS}/{rel}.sig"


def unsigned_files(key: bytes) -> list[str]:
    """Tracked state files without a valid signature (signatures, sessions and reports aside)."""
    files = out(git("ls-files", cwd=STATE)).splitlines()
    return [f for f in files if f and not f.startswith((f"{SIGS}/", "sessions/", "reports/",
                                                          f"{VOUCHED}/"))
            and f not in ("README.md", ".gitignore", SIGNER_MARK) and not signed(f, key)]


def trust() -> list[str]:
    """Signs every state file as it is now: once, after reading them (git log in the state
    repo), when signatures are first introduced or something was stored without the key."""
    ensure_state()
    key = mac_key()
    rels = unsigned_files(key)
    sigs = [s for s in (sign(r, key) for r in rels) if s]
    if has_signer():   # and the code files a machine without the PC key stored
        from .claude import runs_code
        code = [f for f in out(git("ls-files", "claude", cwd=STATE)).splitlines()
                if f and runs_code(f) and not pc_signed(f)]
        sigs += [s for s in (pc_sign_file(r) for r in code) if s]
        rels += [r for r in code if r not in rels]
    if sigs:
        commit_state(f"trust {len(sigs)} file(s)", sigs)
    return rels


# The PCs' signing key (ssh ed25519, .dc/pc-signer): only PCs hold it, never a web session or a
# runner, which hold the age key. State files that run code (hooks, tools, settings) and the
# PCs' vouches for devcloud count only with its signature, so the age key alone (a web session
# talked into misusing it) cannot run code on a PC or move web sessions to a commit of its own.
# Web sessions check them with the public key their environment pins (DC_PC_SIGNER).
SIGNER = os.path.join(DC, "pc-signer")
SIGNER_ENV = "DC_PC_SIGNER"
SIGN_NS = "devcloud"


def ssh_keygen() -> str | None:
    found = shutil.which("ssh-keygen")
    if found:
        return found
    for c in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "OpenSSH", "ssh-keygen.exe"),
              os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "usr", "bin", "ssh-keygen.exe")):
        if os.path.isfile(c):
            return c
    return None


def has_signer() -> bool:
    return not EPHEMERAL and os.path.isfile(SIGNER)


def _pub_line(text: str) -> str | None:
    p = text.split()
    return f"{p[0]} {p[1]}" if len(p) >= 2 and p[0] == "ssh-ed25519" else None


def signer_pub() -> str | None:
    """The PCs' public signing key: this PC's own, else the one the environment pins."""
    if not EPHEMERAL:
        try:
            return _pub_line(read(SIGNER + ".pub").decode())
        except OSError:
            pass
        k = ssh_keygen() if os.path.isfile(SIGNER) else None
        if k:   # the key without its .pub (copied by hand): the public half from it
            r = run([k, "-y", "-f", SIGNER], check=False)
            pub = _pub_line(r.stdout.decode(errors="replace")) if r.returncode == 0 else None
            if pub:
                write(SIGNER + ".pub", (pub + "\n").encode())
                return pub
    return _pub_line(os.environ.get(SIGNER_ENV, ""))


def pc_key_expected() -> bool:
    """A PC signing key exists somewhere, so code and pc vouches need its signature here: a web
    session always (it pins the key with DC_PC_SIGNER; without it, nothing), a PC once it has
    seen the state repo's mark (remembered locally: whoever writes the state repo can delete it)."""
    if os.environ.get(SIGNER_ENV, "").strip():
        return True   # set: a value that does not parse checks nothing
    if EPHEMERAL:
        return not CI
    seen = os.path.join(DC, "pc-signer-seen")
    if os.path.isfile(seen):
        return True
    if os.path.isfile(SIGNER) or os.path.isfile(os.path.join(STATE, SIGNER_MARK)):
        try:
            write(seen, b"")
        except OSError:
            pass
        return True
    return False


def ensure_signer() -> None:
    """A PC's signing key, made once (another PC of yours gets the same one with `dc key join`)."""
    if EPHEMERAL or os.path.isfile(SIGNER) or INSTANCE.team:
        return
    if pc_key_expected():
        # another PC made it (the mark is no proof of anything, it only stops a second key)
        say("warning: no PC signing key here: `dc key join` gets it from your other PC "
            "(until then, code from the state repo is not applied here)")
        return
    k = ssh_keygen()
    if not k:
        say("warning: no ssh-keygen here, so no PC signing key: code files and vouches stay "
            "checked by the age key alone")
        return
    os.makedirs(DC, exist_ok=True)
    restrict(DC)   # the key inherits this user's ACL
    run([k, "-q", "-t", "ed25519", "-N", "", "-C", "devcloud-pc", "-f", SIGNER])
    restrict(SIGNER)
    write(os.path.join(STATE, SIGNER_MARK), read(SIGNER + ".pub"))
    commit_state("PC signing key", [SIGNER_MARK])
    say(f"new PC signing key in {SIGNER}; web environments pin it ({SIGNER_ENV}, `dc web-env`)")


SIGNER_MARK = "pc-signer.pub"   # in the state repo: a PC has made the key (never trusted)


def pc_sign(msg: bytes) -> str:
    k = ssh_keygen()
    if not k or not has_signer():
        raise Fail("no PC signing key here")
    return run([k, "-Y", "sign", "-q", "-f", SIGNER, "-n", SIGN_NS], input=msg).stdout.decode()


def pc_ok(msg: bytes, sig, pub: str) -> bool:
    """sig is the PCs' key's signature of msg."""
    k = ssh_keygen()
    if not k or not isinstance(sig, str) or "BEGIN SSH SIGNATURE" not in sig:
        return False
    # the ones checked before (each check is an ssh-keygen run, ~30 ms; push runs after every reply)
    h = hashlib.sha256(b"\0".join([pub.encode(), msg, sig.encode()])).hexdigest()
    cache = os.path.join(DC, "pc-verified")
    if not EPHEMERAL and _VERIFIED.get(cache) is None:
        try:
            _VERIFIED[cache] = set(read(cache).decode().split())
        except OSError:
            _VERIFIED[cache] = set()
    if h in _VERIFIED.get(cache, ()):
        return True
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        allowed, sf = os.path.join(d, "allowed"), os.path.join(d, "sig")
        write(allowed, f'devcloud namespaces="{SIGN_NS}" {pub}\n'.encode())
        write(sf, sig.encode())
        ok = run([k, "-Y", "verify", "-f", allowed, "-I", "devcloud", "-n", SIGN_NS, "-s", sf],
                 input=msg, check=False).returncode == 0
    if ok and not EPHEMERAL:
        seen = _VERIFIED[cache]
        seen.add(h)
        write(cache, ("\n".join(sorted(seen)[-2000:]) + "\n").encode())
    return ok


_VERIFIED: dict[str, set[str]] = {}


def _pcsig_file(rel: str) -> str:
    return os.path.join(STATE, SIGS, *rel.split("/")) + ".pcsig"


def _state_msg(rel: str, digest: str) -> bytes:
    return f"state\0{rel}\0{digest}".encode()


def pc_signed(rel: str) -> bool:
    """The state file rel, as it is now, was stored by a PC; True only where no PC key exists
    yet (the age key's signature alone, as before) and on runners."""
    pub = signer_pub()
    if pub is None:   # a PC without the key, a web session without DC_PC_SIGNER: nothing
        return not pc_key_expected()
    digest = file_sha(os.path.join(STATE, *rel.split("/")))
    try:
        sig = read(_pcsig_file(rel)).decode()
    except (OSError, UnicodeDecodeError):
        return False
    return bool(digest) and pc_ok(_state_msg(rel, digest or ""), sig, pub)


def pc_sign_file(rel: str) -> str | None:
    """A PC signs the state file rel as it is now; the signature's state path when it changed."""
    digest = file_sha(os.path.join(STATE, *rel.split("/")))
    if not digest or not has_signer() or pc_signed(rel):
        return None
    write(_pcsig_file(rel), pc_sign(_state_msg(rel, digest)).encode())
    return f"{SIGS}/{rel}.pcsig"


VOUCHED = "vouched"   # vouched/<kind>/<repo>.json {sha: mac}: commits a machine holding the age key vouched for
VOUCH_KINDS = ("pc", "web")   # pc: a PC's own devcloud (web-boot.sh takes only these); web: claude/* heads
VOUCH_KEEP = 300      # per repo and kind, newest last


def _commit_mac(kind: str, repo: str, sha: str, key: bytes) -> str:
    return hmac.new(key, f"commit\0{kind}\0{repo}\0{sha}".encode(), "sha256").hexdigest()


def _vouched_rel(kind: str, repo: str) -> str:
    if kind not in VOUCH_KINDS or not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
        raise Fail(f"{kind!r} {repo!r}: not a vouch kind and repository name")
    return f"{VOUCHED}/{kind}/{repo}.json"


def _vouched(kind: str, repo: str) -> dict:
    try:
        d = json.loads(read(os.path.join(STATE, *_vouched_rel(kind, repo).split("/"))))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def _commit_msg(kind: str, repo: str, sha: str) -> bytes:
    return f"commit\0{kind}\0{repo}\0{sha}".encode()


def _mac_ok(mac, kind: str, repo: str, sha: str, key: bytes) -> bool:
    return (isinstance(mac, str) and re.fullmatch(r"[0-9a-f]{64}", mac) is not None
            and hmac.compare_digest(mac, _commit_mac(kind, repo, sha, key)))


def _ssh_rel(repo: str) -> str:
    """A PC's own vouches, signed by its PC key (vouched/pc keeps the age key's MACs for web
    images that predate the key; a session that knows the key ignores those)."""
    _vouched_rel("pc", repo)
    return f"{VOUCHED}/pc-ssh/{repo}.json"


def _read_json(rel: str) -> dict:
    try:
        d = json.loads(read(os.path.join(STATE, *rel.split("/"))))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def vouched(repo: str, sha: str, key: bytes | None = None, kind: str = "web") -> bool:
    """A machine holding the age key (kind pc: the PC signing key, once one exists) vouched for
    commit sha of repo: someone with only the GitHub token can push commits, but not make them
    pass this (each entry carries its own MAC or signature)."""
    if kind == "pc" and pc_key_expected():
        pub = signer_pub()
        return bool(pub) and pc_ok(_commit_msg(kind, repo, sha), _read_json(_ssh_rel(repo)).get(sha),
                                   pub or "")
    return _mac_ok(_vouched(kind, repo).get(sha), kind, repo, sha, key or mac_key())


def vouch(repo: str, shas: list[str], key: bytes | None = None, kind: str = "web") -> list[str]:
    """Vouches for commits this machine made or took in (a PC's devcloud, a web session's claude/*
    branches); a state commit (and pull) only when one is new. Returns the new ones."""
    key = key or mac_key()
    shas = [s for s in dict.fromkeys(shas) if re.fullmatch(r"[0-9a-f]{40}", s)]
    ssh = kind == "pc" and has_signer()
    if kind == "pc" and not ssh and pc_key_expected():
        return []   # a PC without the key while one exists: its vouch would not count

    def missing() -> tuple[dict, dict, list[str], list[str]]:
        d, sd = _vouched(kind, repo), (_read_json(_ssh_rel(repo)) if ssh else {})
        pub = signer_pub() or ""
        return (d, sd, [s for s in shas if not _mac_ok(d.get(s), kind, repo, s, key)],
                [s for s in shas if ssh and not pc_ok(_commit_msg(kind, repo, s), sd.get(s), pub)])

    if not any(missing()[2:]):
        return []   # the common case: nothing new, no pull
    ensure_state()
    d, sd, new, new_ssh = missing()
    # every signature first: a failing ssh-keygen must leave no half-written state file
    for s in new_ssh:
        sd[s] = pc_sign(_commit_msg(kind, repo, s))
    for s in new:
        d[s] = _commit_mac(kind, repo, s, key)
    rels = ([_vouched_rel(kind, repo)] if new else []) + ([_ssh_rel(repo)] if new_ssh else [])
    for rel, data in zip(rels, ([d] if new else []) + ([sd] if new_ssh else [])):
        write(os.path.join(STATE, *rel.split("/")),
              (json.dumps(dict(list(data.items())[-VOUCH_KEEP:]), indent=0) + "\n").encode())
    both = list(dict.fromkeys(new + new_ssh))
    commit_state(f"vouch {kind} {repo} {both[-1][:12]}", rels)
    return both


def revouch(old: bytes, new: bytes) -> list[str]:
    """Key rotation: every valid vouch re-made with the new key; the changed state paths (the PC
    key's vouches, in vouched/pc-ssh, do not depend on the age key)."""
    changed = []
    for kind in VOUCH_KINDS:
        folder = os.path.join(STATE, VOUCHED, kind)
        for f in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
            repo = f.removesuffix(".json")
            if not f.endswith(".json") or not re.fullmatch(r"[A-Za-z0-9._-]+", repo):
                continue
            d = {s: _commit_mac(kind, repo, s, new) for s, m in _vouched(kind, repo).items()
                 if _mac_ok(m, kind, repo, s, old)}
            rel = _vouched_rel(kind, repo)
            write(os.path.join(STATE, *rel.split("/")), (json.dumps(d, indent=0) + "\n").encode())
            changed.append(rel)
    return changed


def head_sha(root: str) -> str:
    return out(git("rev-parse", "HEAD", cwd=root, check=False))


def vouch_self(key: bytes | None = None) -> None:
    """A PC vouches for its own devcloud checkout: web sessions take in only these updates
    (web-boot.sh), so a push with the GitHub token alone does not reach them."""
    sha = head_sha(ROOT)
    if sha:
        vouch("devcloud", [sha], key, kind="pc")


def encrypt(data: bytes) -> bytes:
    return run([tool("age"), "-r", only_recipient(recipient_keys())], input=data).stdout


def decrypt(data: bytes) -> bytes:
    return run([tool("age"), "-d", "-i", KEY], input=data).stdout


# ---------------------------------------------------------------- projects

class Project:
    def __init__(self, root: str, name: str, repo: str | None):
        self.root, self.name, self.repo = root, name, repo


def project(path: str | None = None) -> Project | None:
    """The git repo around path (default: the working directory), named after its GitHub repo."""
    r = run(["git", "-C", path or os.getcwd(), "rev-parse", "--show-toplevel"], check=False)
    if r.returncode != 0:
        return None
    root = os.path.normpath(out(r))
    if os.path.normcase(root) == os.path.normcase(os.path.normpath(ROOT)):
        return None
    url = out(run(["git", "-C", root, "remote", "get-url", "origin"], check=False))
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    repo = m.group(1) if m else None
    return Project(root, repo.split("/")[1] if repo else os.path.basename(root), repo)


def need_project() -> Project:
    p = project()
    if not p:
        raise Fail("run this inside a project (a git repo)")
    return p


def registry() -> dict:
    try:
        return json.loads(read(os.path.join(STATE, "projects.json")))
    except (OSError, ValueError):
        return {}


def register(p: Project) -> None:
    """Remembers where the project lives on this OS (not for sandboxes or CI): a team project
    in its team's local bindings (bound.json, never in the team's state), the rest in the
    personal registry."""
    if EPHEMERAL:
        return
    try:
        inst = instance_for(p)
    except Fail:
        return
    if inst.team:
        if p.repo and inst.bindings().get(p.repo.lower()) != p.root:
            inst.bind(p.repo, p.root)
        return
    if INSTANCE.team:   # STATE is a team's now: the personal registry is not there
        return
    reg = registry()
    e = reg.setdefault(p.name, {})
    if e.get("repo") == p.repo and e.get("paths", {}).get(OS) == p.root:
        return
    e["repo"] = p.repo
    e.setdefault("paths", {})[OS] = p.root
    write(os.path.join(STATE, "projects.json"), json.dumps(reg, indent=1, sort_keys=True).encode())
    commit_state(f"project {p.name}", ["projects.json"])


def known_projects() -> list[Project]:
    """The current project plus every registered one that exists on this machine."""
    seen, res = set(), []
    cur = project()
    if cur:
        register(cur)
        res.append(cur)
        seen.add(cur.name)
    for name, e in sorted(registry().items()):
        path = e.get("paths", {}).get(OS)
        if name not in seen and path and os.path.isdir(path):
            res.append(Project(path, name, e.get("repo")))
            seen.add(name)
    for inst in joined():   # team projects, from this machine's bindings
        for path in sorted(inst.bindings().values()):
            tp = project(path) if path and os.path.isdir(path) else None
            if tp and tp.name not in seen:
                res.append(tp)
                seen.add(tp.name)
    return res


def projects_dir() -> str:
    """Where new project clones go: CLAUDE_PROJECTS_DIR, else the folder devcloud lives in (unless
    that is the home folder), else ~/Projects: the same rule as the user's launchers."""
    d = os.environ.get("CLAUDE_PROJECTS_DIR")
    if not d:
        d = os.path.dirname(ROOT)
        if os.path.normcase(os.path.normpath(d)) == os.path.normcase(os.path.normpath(home())):
            d = os.path.join(home(), "Projects")
    return os.path.normpath(os.path.abspath(os.path.expanduser(d)))


def clone_missing() -> list[Project]:
    """Clones the registered projects that are not on this machine (into their recorded path when
    it is free and its parent exists, else projects_dir()/name) and registers them here. A clone
    of the same repo already at the recorded path or at projects_dir()/name is adopted
    (registered), not cloned again. Returns the ones cloned."""
    if EPHEMERAL or INSTANCE.team:
        return []
    cloned = []

    def reg(p: Project) -> None:
        try:
            register(p)
        except Fail as ex:
            say(f"warning: {p.name} not registered: {ex}")

    for name, e in sorted(registry().items()):
        repo = e.get("repo")
        if not repo:
            continue
        path = e.get("paths", {}).get(OS)
        default = os.path.join(projects_dir(), name)
        adopted = False
        for c in (path, default):
            if c and os.path.isdir(c):
                found = project(c)
                if found and found.repo and found.repo.lower() == repo.lower():
                    reg(Project(c, name, repo))
                    adopted = True
                    break
        if adopted:
            continue
        if path and not os.path.exists(path) and os.path.isdir(os.path.dirname(path)):
            target = path
        elif not os.path.isdir(default) or not os.listdir(default):
            target = default
        else:
            say(f"warning: {default} exists and is not {repo}, {name} not cloned")
            continue
        say(f"cloning {repo} into {target}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        r = git("clone", "-q", f"{GH}/{repo}.git", target, check=False)
        if r.returncode != 0:
            say(f"warning: could not clone {repo}: {(r.stderr or b'').decode(errors='replace').strip()[-300:]}")
            continue
        p = Project(target, name, repo)
        reg(p)
        cloned.append(p)
    return cloned
