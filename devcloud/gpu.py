"""GPU jobs on a free cloud GPU: Modal (monthly credits, spend limit 0 $), then Kaggle (GPU
quota, slower to start), then Colab (no API: prints the manual steps). --long tries Kaggle
first. A provider without its token, or that fails (quota, credits), passes the job on; a
failure of the job's own script stops there. Kaggle's dataset and kernel are deleted after
each job.

A job is a JSON spec in the project:

    {"name": "lls-sep",                  Modal app dc-<name>, Kaggle dataset/kernel dc-<name>
     "script": "separate.py",            next to the spec
     "files": ["../pkg/helper.py"],      shipped next to the script (flat, by base name)
     "pip": ["torch", "soundfile"],      "apt": ["build-essential"] (Modal only)
     "prepare": true,                    `script --prepare` once: Modal image build, Kaggle start
     "gpu": "T4", "kaggle_gpu": "NvidiaTeslaT4", "timeout": 3600}

The script runs as `python script IN_DIR OUT_DIR ARGS...` with the inputs in IN_DIR (by base
name) and writes its outputs into OUT_DIR, which come back into --out. DC_GPU_CACHE is a
folder for the job's cached data (Modal: baked into the image by --prepare).
Tokens: MODAL_TOKEN_ID/MODAL_TOKEN_SECRET, KAGGLE_USERNAME/KAGGLE_KEY in the environment or
the global/project secrets. The modal and kaggle CLIs go into .dc/<platform>/bin.

In a Claude Code web session the sandbox's proxy cannot carry Modal's gRPC (and blocks the
Kaggle API), so the job is relayed: inputs to Drive, `dc gpu` in a `dc run` job on GitHub
Actions, outputs back from Drive. The spec and its files go through Drive too, so the job
runs on the default branch and the current work need not be pushed.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from . import core, drive, run, secrets
from .core import Fail, say

HERE = os.path.dirname(os.path.abspath(__file__))
CLIS = {"modal": ["modal==1.6.4"], "kaggle": ["kaggle==2.2.5", "--with", "six"]}  # kaggle 2.2.5 imports six without depending on it
TOKENS = ("MODAL_", "KAGGLE_")


class Skip(Exception):
    pass


def spec_of(path: str) -> dict:
    """The job spec with absolute 'dir' and 'ship' (script first, then files)."""
    try:
        s = json.loads(core.read(path))
    except (OSError, ValueError) as e:
        raise Fail(f"{path}: {e}")
    for k in ("name", "script"):
        if not s.get(k):
            raise Fail(f"{path}: no '{k}'")
    d = os.path.dirname(os.path.abspath(path))
    ship = [os.path.normpath(os.path.join(d, f)) for f in [s["script"], *s.get("files", [])]]
    for f in ship:
        if not os.path.isfile(f):
            raise Fail(f"{path}: {f} not found")
    names = [os.path.basename(f) for f in ship]
    if len(set(names)) != len(names):
        raise Fail(f"{path}: two shipped files share a base name")
    s.update(dir=d, ship=ship)
    return s


def cli(name: str) -> str | None:
    """The modal/kaggle CLI in .dc/<platform>/bin, installed with uv on first use."""
    exe = core.tool(name)
    if os.path.isfile(exe):
        return exe
    uv = core.tool("uv")
    if not os.path.isfile(uv):
        return shutil.which(name)
    env = dict(os.environ, UV_TOOL_DIR=os.path.join(core.LOCAL, "tools"), UV_TOOL_BIN_DIR=core.BIN)
    env.pop("VIRTUAL_ENV", None)
    say(f"installing the {name} CLI")
    r = subprocess.run([uv, "tool", "install", "-q", "--python", "3.14", *CLIS[name]], env=env,
                       stdin=subprocess.DEVNULL, stdout=sys.stderr)
    return exe if r.returncode == 0 and os.path.isfile(exe) else shutil.which(name)


def token_env(p: core.Project | None) -> dict:
    """The environment plus the provider tokens from the secrets (empty values skipped: they
    would hide ~/.modal.toml or kaggle.json)."""
    env = dict(os.environ)
    try:
        stored = secrets.env_for(p)
    except Fail:
        stored = {}
    for k, v in stored.items():
        if k.startswith(TOKENS) and v and not env.get(k):
            env[k] = v
    return env


def _run(cmd: list[str], env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, stdin=subprocess.DEVNULL, env=env)


def _bundle(s: dict, d: str, extra: dict) -> None:
    os.makedirs(d, exist_ok=True)
    for f in s["ship"]:
        shutil.copy(f, d)
    meta = {k: v for k, v in s.items() if k not in ("dir", "ship")}
    with open(os.path.join(d, "job.json"), "w") as f:
        json.dump({**meta, **extra}, f)


def modal(s: dict, ins: list[str], out: str, args: list[str], env: dict) -> None:
    exe = cli("modal")
    if not exe:
        raise Skip("no modal CLI")
    if not (env.get("MODAL_TOKEN_ID") or os.path.isfile(os.path.expanduser("~/.modal.toml"))):
        raise Skip("no Modal token (MODAL_TOKEN_ID/MODAL_TOKEN_SECRET)")
    with tempfile.TemporaryDirectory() as d:
        job, status = os.path.join(d, "job"), os.path.join(d, "status.json")
        os.makedirs(job)
        _bundle(s, job, {})
        e = dict(env, DC_GPU_JOB=job, DC_GPU_IN=json.dumps(ins), DC_GPU_OUT=out,
                 DC_GPU_ARGS=json.dumps(args), DC_GPU_STATUS=status, PYTHONIOENCODING="utf-8")
        rc = subprocess.call([exe, "run", os.path.join(HERE, "gpu_modal.py")], env=e,
                             stdin=subprocess.DEVNULL, stdout=sys.stderr)
        job_rc = job_status(status)
    if job_rc:
        raise Fail(f"modal: the job failed ({job_rc}); not retried elsewhere")
    if rc != 0:
        raise Skip(f"modal run failed ({rc})")


def job_status(path: str) -> int:
    """The job's own exit code from the provider's status file, 0 when there is none."""
    try:
        with open(path) as f:
            return int(json.load(f).get("rc") or 0)
    except (OSError, ValueError, AttributeError):
        return 0


def _kaggle_user(env: dict) -> str:
    if env.get("KAGGLE_USERNAME"):
        return env["KAGGLE_USERNAME"]
    p = os.path.join(env.get("KAGGLE_CONFIG_DIR", os.path.expanduser("~/.kaggle")), "kaggle.json")
    if os.path.isfile(p):
        with open(p) as f:
            return json.load(f)["username"]
    raise Skip("no Kaggle token (KAGGLE_USERNAME/KAGGLE_KEY)")


def kaggle(s: dict, ins: list[str], out: str, args: list[str], env: dict) -> None:
    """The job and its inputs as a private dataset, gpu_kaggle.py as a private GPU kernel
    reading it; waits for the kernel, downloads its outputs, then deletes both."""
    exe = cli("kaggle")
    if not exe:
        raise Skip("no kaggle CLI")
    user = _kaggle_user(env)
    nonce = os.urandom(8).hex()          # the outputs must come from this upload
    slug = f"dc-{s['name'][:30]}-{nonce[:6]}"
    ds, kn = f"{user}/{slug}-in", f"{user}/{slug}"
    with tempfile.TemporaryDirectory() as d:
        data, kern, res = (os.path.join(d, x) for x in ("data", "kernel", "out"))
        names = [os.path.basename(f) for f in ins]
        reserved = {os.path.basename(f) for f in s["ship"]} | {"job.json", "dataset-metadata.json"}
        if set(names) & reserved:
            raise Skip("an input has the name of a job file")
        _bundle(s, data, {"nonce": nonce, "args": args, "inputs": names})
        for f in ins:
            shutil.copy(f, data)
        with open(os.path.join(data, "dataset-metadata.json"), "w") as f:
            json.dump({"title": f"{slug}-in", "id": ds, "licenses": [{"name": "CC0-1.0"}]}, f)
        try:
            _kaggle_job(exe, env, s, data, kern, res, ds, kn, nonce, out)
        finally:
            _kaggle_clean(exe, env, ds, kn)   # nothing of the job stays on Kaggle


def _kaggle_clean(exe, env, ds, kn) -> None:
    _run([exe, "kernels", "delete", kn, "-y"], env)
    _run([exe, "datasets", "delete", ds, "-y"], env)


def _kaggle_job(exe, env, s, data, kern, res, ds, kn, nonce, out) -> None:
    r = _run([exe, "datasets", "create", "-p", data, "-q"], env)   # private by default
    if r.returncode != 0:
        raise Skip(f"kaggle dataset upload failed: {(r.stderr or r.stdout).strip()[-300:]}")
    say("kaggle: inputs uploaded, waiting for the dataset")
    _kaggle_wait(exe, env, ["datasets", "status", ds], ("ready",), ("error",), 900)
    os.makedirs(kern)
    shutil.copy(os.path.join(HERE, "gpu_kaggle.py"), kern)
    with open(os.path.join(kern, "kernel-metadata.json"), "w") as f:
        json.dump({"id": kn, "title": kn.split("/")[1], "code_file": "gpu_kaggle.py",
                   "language": "python", "kernel_type": "script", "is_private": True,
                   "enable_gpu": True, "enable_internet": True,
                   "machine_shape": s.get("kaggle_gpu", "NvidiaTeslaT4"),
                   "dataset_sources": [ds]}, f)
    r = _run([exe, "kernels", "push", "-p", kern], env)
    if r.returncode != 0 or "error" in r.stdout.lower():
        raise Skip(f"kaggle kernel push failed: {(r.stderr or r.stdout).strip()[-300:]}")
    say("kaggle: kernel running")
    _kaggle_wait(exe, env, ["kernels", "status", kn], ("complete",), ("error", "cancel"),
                 max(3600, int(s.get("timeout", 3600))) * 3)
    os.makedirs(res)
    r = _run([exe, "kernels", "output", kn, "-p", res], env)
    try:
        with open(os.path.join(res, "dc-out.json")) as f:
            got = json.load(f)
    except (OSError, ValueError):
        raise Skip(f"kaggle: no outputs {(r.stderr or r.stdout).strip()[-300:]}")
    if got.get("nonce") != nonce:
        raise Skip("kaggle: the outputs are another job's (two jobs at once?)")
    if got.get("rc"):
        raise Fail(f"kaggle: the job failed ({got['rc']}); not retried elsewhere")
    for n in got["files"]:
        if flat(n):                     # names come from the remote side: never a path
            shutil.move(os.path.join(res, n), os.path.join(out, n))


def flat(name: object) -> bool:
    return (isinstance(name, str) and name not in ("", ".", "..") and "/" not in name
            and "\\" not in name and ":" not in name)


def _kaggle_wait(exe, env, args, ok, bad, timeout) -> None:
    end = time.time() + timeout
    while time.time() < end:
        time.sleep(20)                   # the status right after a push is the previous run's
        st = (_run([exe, *args], env).stdout or "").lower()
        if any(w in st for w in ok):
            return
        if any(w in st for w in bad):
            raise Skip(f"kaggle: {st.strip()[-300:]}")
    raise Skip("kaggle: timed out")


def colab(s: dict, ins: list[str], out: str, args: list[str], env: dict) -> None:
    files = " ".join(os.path.basename(f) for f in s["ship"] + ins)
    pip = " ".join(f'"{x}"' for x in s.get("pip", []))
    raise Skip(
        f"Colab has no job API; by hand: open a GPU notebook, upload {files}, then run "
        f"'!pip install -q {pip}' and "
        f"'!mkdir -p in out && mv {' '.join(os.path.basename(f) for f in ins)} in/ && "
        f"python {s['script']} in out {' '.join(args)}' and download out/* to {out}")


def dispatch(p: core.Project | None, spec: str, ins: list[str], out: str, args: list[str],
             long: bool) -> int:
    s = spec_of(spec)
    ins = [os.path.abspath(f) for f in ins]
    for f in ins:
        if not os.path.isfile(f):
            raise Fail(f"{f}: no such file")
    if len({os.path.basename(f) for f in ins}) != len(ins):
        raise Fail("two inputs share a base name")
    out = os.path.abspath(out)
    os.makedirs(out, exist_ok=True)
    if os.environ.get("CLAUDE_CODE_REMOTE") and not core.CI:
        return relay(p, spec, ins, out, args, long)
    env = token_env(p)
    for prov in ([kaggle, modal, colab] if long else [modal, kaggle, colab]):
        try:
            say(f"gpu: trying {prov.__name__}")
            prov(s, ins, out, args, env)
            say(f"gpu: {prov.__name__} done")
            return 0
        except Skip as e:
            say(f"gpu: {prov.__name__}: {e}")
    return 1


def relay_command(spec_rel: str, args: list[str], long: bool, gpu_type: str | None) -> str:
    """The Actions job's command: the provider CLIs (no uv on the runner), then `dc gpu` on the
    inputs by glob, so their names stay out of a public repo's logs."""
    setup = []
    for pkg, *rest in CLIS.values():
        extra = [f"--preinstall {shlex.quote(w)}" for k, w in zip(rest[::2], rest[1::2]) if k == "--with"]
        setup.append(f"pipx install -q {' '.join(extra + [shlex.quote(pkg)])} >/dev/null")
    gpu = ["./.devcloud/dc", "gpu", *(["--long"] if long else []),
           *(["--gpu", gpu_type] if gpu_type else []), spec_rel]
    tail = f" -- {shlex.join(args)}" if args else ""
    return " && ".join(setup + [f"{shlex.join(gpu)} --in dc-gpu-in/* --out dc-gpu-out{tail}"])


def relay_bundle(s: dict, d: str) -> None:
    """The spec as job.json with its script and files flat next to it."""
    os.makedirs(d, exist_ok=True)
    names = [os.path.basename(f) for f in s["ship"]]
    for f in s["ship"]:
        shutil.copy(f, d)
    meta = {k: v for k, v in s.items() if k not in ("dir", "ship")}
    meta.update(script=names[0], files=names[1:])
    with open(os.path.join(d, "job.json"), "w") as f:
        json.dump(meta, f)


def relay(p: core.Project | None, spec: str, ins: list[str], out: str, args: list[str],
          long: bool) -> int:
    if not p or not p.repo:
        raise Fail("relaying a GPU job from the web needs a project with a GitHub origin")
    s = spec_of(spec)
    base = f"gpu-relay/{uuid.uuid4().hex[:8]}"
    say(f"gpu: web session, relaying through GitHub Actions ({base} on Drive)")
    try:
        with tempfile.TemporaryDirectory() as t:
            relay_bundle(s, t)
            drive.put(p, t, f"{base}/job", [])
        for f in ins:
            drive.rclone("copyto", f, drive.remote(p, f"{base}/in/{os.path.basename(f)}"))
        cmd = relay_command("dc-gpu-job/job.json", args, long, os.environ.get("DC_GPU_TYPE"))
        rc = run.dispatch(p, [cmd], "ubuntu-latest", [f"{base}/in dc-gpu-in", f"{base}/job dc-gpu-job"],
                          [f"dc-gpu-out {base}/out"], [], True, ref=run.default_branch(p))
        if rc == 0:
            drive.get(p, f"{base}/out", out)
        return rc
    finally:
        drive.rclone("purge", drive.remote(p, base), check=False)
        drive.rclone("rmdirs", drive.remote(p, "gpu-relay"), check=False)   # gone once empty


def login(provider: str) -> None:
    """dc gpu login modal|kaggle: the provider's token through its own sign-in, stored in the
    global secrets (every machine and job gets it from there)."""
    if not core.tty():
        raise Fail("dc gpu login signs in through the browser: run it in a terminal")
    if provider == "modal":
        exe = cli("modal")
        if not exe:
            raise Fail("could not install the modal CLI")
        cfg = os.environ.get("MODAL_CONFIG_PATH") or os.path.expanduser("~/.modal.toml")
        if subprocess.run([exe, "token", "new"], check=False).returncode != 0:   # the browser; writes cfg
            raise Fail("modal token new did not finish")
        import tomllib
        try:
            with open(cfg, "rb") as f:
                profiles = [v for v in tomllib.load(f).values() if isinstance(v, dict) and v.get("token_id")]
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise Fail(f"could not read the Modal token from {cfg}: {e}") from None
        prof = next((v for v in profiles if v.get("active")), profiles[0] if len(profiles) == 1 else None)
        if not prof:
            raise Fail(f"no active Modal profile in {cfg}")
        secrets.set_global({"MODAL_TOKEN_ID": prof["token_id"], "MODAL_TOKEN_SECRET": prof["token_secret"]})
        say("Modal token stored in the global secrets")
        return
    import webbrowser
    start = time.time()
    url = "https://www.kaggle.com/settings/account"
    say(f"Kaggle: {url} > API > Create Legacy API Key: the browser downloads kaggle.json. "
        "Waiting for it in Downloads (Ctrl+C stops)")
    webbrowser.open(url)
    down = os.path.join(os.path.expanduser("~"), "Downloads")
    found, data = None, {}
    while not (isinstance(data, dict) and data.get("username") and data.get("key")):
        if time.time() - start > 600:
            raise Fail(f"no new kaggle.json with a username and key in {down}: "
                       "`dc secrets set --global KAGGLE_USERNAME=.. KAGGLE_KEY=..`")
        time.sleep(2)
        names = os.listdir(down) if os.path.isdir(down) else []
        found = next((os.path.join(down, n) for n in names if n.startswith("kaggle") and n.endswith(".json")
                      and os.path.getmtime(os.path.join(down, n)) >= start - 5), None)
        try:   # a browser may make the file empty first and fill it at the end
            with open(found or "", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
    secrets.set_global({"KAGGLE_USERNAME": data["username"], "KAGGLE_KEY": data["key"]})
    say("Kaggle token stored in the global secrets")
    if run._yes(f"delete {found} (the key is stored now)?"):
        os.remove(found)
