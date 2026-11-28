"""Another machine of yours gets the personal age key without copying it by hand.

The new machine makes a one-off key, leaves its public half in the state repo
(devices/<id>.pub) and shows a code; on a machine that has the key, `dc key add CODE` seals the
age key to that public key (devices/<id>.age) and shows a code back, which the new machine checks
against the key it receives. The first code stops anyone who can write the state repo from
getting the key sealed to their own; the second stops them from handing the new machine a key of
their own (with a recipients.txt to match).
"""
from __future__ import annotations

import hashlib
import os
import re
import time

from . import core, team
from .core import Fail, say

DIR = "devices"
WAIT = 30 * 60
ID_RE = re.compile(r"[0-9a-f]{12}")


def _tmp() -> str:
    return os.path.join(core.DC, "device-key.txt")


def _secret(text: str) -> str:
    keys = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("AGE-SECRET-KEY-")]
    if len(keys) != 1:
        raise Fail("the device answer holds no age key")
    return keys[0]


def _wait(did: str) -> bool:
    say("waiting for the other machine (Ctrl+C stops; `dc key join` again later picks it up)")
    end = time.time() + WAIT
    while time.time() < end:
        time.sleep(10)
        r = core.gh("api", f"repos/{core.state_repo()}/contents/{DIR}/{did}.age", "--silent", check=False)
        if r.returncode == 0:
            return True
    return False


def _ask(did: str, pub: str) -> None:
    """devices/<did>.pub in the remote state repo (commit_state also pushes one an earlier run
    could not)."""
    req = os.path.join(core.STATE, DIR, did + ".pub")
    if not os.path.isfile(req):
        core.write(req, pub.encode() + b"\n")
    core.commit_state(f"device request {did}", [DIR])


def join(code: str | None = None) -> None:
    """dc key join [CODE], on the machine without the key (CODE: the one `dc key add` showed)."""
    core.use(core.PERSONAL)
    core.ensure_state()
    if os.path.isfile(core.KEY):
        raise Fail(f"this machine already has the age key ({core.KEY})")
    if not os.path.isfile(core.recipients()):
        raise Fail("the state repo has no key yet: `dc setup` here makes one")
    tmp = _tmp()
    if not os.path.isfile(tmp):
        os.makedirs(core.DC, exist_ok=True)
        core.restrict(core.DC)
        core.run([core.tool("age-keygen"), "-o", tmp])
        core.restrict(tmp)
    pub = team._pub(tmp)
    did = hashlib.sha256(pub.encode()).hexdigest()[:12]
    sealed = os.path.join(core.STATE, DIR, did + ".age")
    if not os.path.isfile(sealed):
        _ask(did, pub)
        say(f"this machine's code: {team.key_code(pub)}\n    On a machine of yours that has the "
            "key, run `dc key add` with it (or tell its Claude); it shows a code back")
        if not core.tty():
            say("then `dc key join CODE` here, with that code")
            return
        core.unlock_state()   # the other dc processes here keep working meanwhile
        if not _wait(did):
            say("no answer yet: `dc key join` again later")
            return
        core.ensure_state()
    code = team._norm(code) if code else team._ask_code("the code `dc key add` showed: ")
    if not code:
        raise Fail("`dc key join CODE` with the code `dc key add` showed")
    try:
        key = _secret(core.run([core.tool("age"), "-d", "-i", tmp, sealed], check=False).stdout.decode())
        kpub = core.out(core.run([core.tool("age-keygen"), "-y"], input=key.encode() + b"\n"))
        why = None if team.key_code(kpub) == code else "the code does not match the key that came"
        if why is None and core.recipient_keys() != [kpub]:
            why = "the key that came is not the one the state repo's recipients.txt names"
    except Fail:
        why = "the answer cannot be opened"
    if why:
        # someone else may have written it: drop it and ask again
        os.remove(sealed)
        _ask(did, pub)
        raise Fail(f"{why}; nothing was kept. Check the code on the other machine (someone else "
                   f"may have written the answer). Asked again: `dc key add {team.key_code(pub)}` there")
    core.write(core.KEY, key.encode() + b"\n", private=True)
    core.ensure_key()
    os.remove(tmp)   # before the push: the sealed copy stays in the state repo's history
    os.remove(sealed)
    core.commit_state(f"device joined {did}", [DIR])
    say(f"the age key is on this machine now ({core.KEY})")


def add(code: str | None) -> None:
    """dc key add CODE, on a machine that has the key."""
    core.use(core.PERSONAL)
    core.ensure_state()
    core.ensure_key()
    code = code or team._ask_code("the code `dc key join` showed on the new machine: ")
    if not code:
        raise Fail("dc key add CODE (the code `dc key join` showed on the new machine)")
    code = team._norm(code)
    d = os.path.join(core.STATE, DIR)
    match = None
    for n in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        if n.endswith(".pub") and ID_RE.fullmatch(n[:-4]):
            pub = core.read(os.path.join(d, n)).decode(errors="replace").strip()
            if (team.PUB_RE.fullmatch(pub) and team.key_code(pub) == code
                    and hashlib.sha256(pub.encode()).hexdigest()[:12] == n[:-4]):
                match = (n[:-4], pub)
    if not match:
        raise Fail("no request with that code: run `dc key join` on the new machine first, and "
                   "check the code")
    did, pub = match
    back = team.key_code(team._pub(core.KEY))   # this machine's key, not what a pull may bring
    sealed = core.run([core.tool("age"), "-r", pub],
                      input=_secret(core.read(core.KEY).decode()).encode() + b"\n").stdout
    core.write(os.path.join(d, did + ".age"), sealed)
    os.remove(os.path.join(d, did + ".pub"))
    core.commit_state(f"device add {did}", [DIR])
    say(f"sent. On the new machine, type this code: {back}")
