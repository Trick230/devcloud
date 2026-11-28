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


SIGNER_RE = re.compile(r"-----BEGIN OPENSSH PRIVATE KEY-----[A-Za-z0-9+/=\s]+-----END OPENSSH PRIVATE KEY-----")


def _signer_pub_of(priv: str) -> str:
    """The public half of a signing key that came (written aside first: ssh-keygen reads files)."""
    k = core.ssh_keygen()
    if not k:
        raise Fail("no ssh-keygen here to take the PC signing key")
    aside = core.SIGNER + ".new"
    core.write(aside, priv.encode() + b"\n", private=True)
    try:
        pub = core._pub_line(core.out(core.run([k, "-y", "-f", aside])))
    finally:
        os.remove(aside)
    if not pub:
        raise Fail("the PC signing key that came is not an ed25519 key")
    return pub


def _back(age_pub: str, signer: str | None) -> str:
    """The code `dc key add` shows: both keys it sends."""
    return team.key_code(age_pub if not signer else f"{age_pub}\n{signer}")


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
    had_key = os.path.isfile(core.KEY)
    if had_key and (os.path.isfile(core.SIGNER) or core.EPHEMERAL
                    or not os.path.isfile(os.path.join(core.STATE, core.SIGNER_MARK))):
        raise Fail(f"this machine already has the age key ({core.KEY})"
                   + (f" and the PC signing key ({core.SIGNER})" if os.path.isfile(core.SIGNER) else ""))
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
        text = core.run([core.tool("age"), "-d", "-i", tmp, sealed], check=False).stdout.decode()
        key = _secret(text)
        kpub = core.out(core.run([core.tool("age-keygen"), "-y"], input=key.encode() + b"\n"))
        m = SIGNER_RE.search(text)
        spriv = m.group(0) if m else None
        spub = _signer_pub_of(spriv) if spriv else None
        why = None if _back(kpub, spub) == code else "the code does not match the keys that came"
        if why is None and core.recipient_keys() != [kpub]:
            why = "the key that came is not the one the state repo's recipients.txt names"
        if why is None and had_key and team._pub(core.KEY) != kpub:
            why = "the age key that came is not this machine's"
    except Fail as e:
        if not core.ssh_keygen():
            raise Fail(f"{e}: install OpenSSH (ssh-keygen), then `dc key join` again") from e
        why = "the answer cannot be opened"
    if why:
        # someone else may have written it: drop it and ask again
        os.remove(sealed)
        _ask(did, pub)
        raise Fail(f"{why}; nothing was kept. Check the code on the other machine (someone else "
                   f"may have written the answer). Asked again: `dc key add {team.key_code(pub)}` there")
    if not had_key:
        core.write(core.KEY, key.encode() + b"\n", private=True)
    core.ensure_key()
    if spriv and spub and not os.path.isfile(core.SIGNER) and not core.EPHEMERAL:
        core.write(core.SIGNER, spriv.encode() + b"\n", private=True)
        core.write(core.SIGNER + ".pub", f"{spub} devcloud-pc\n".encode())
    os.remove(tmp)   # before the push: the sealed copy stays in the state repo's history
    os.remove(sealed)
    core.commit_state(f"device joined {did}", [DIR])
    say(f"the age key is on this machine now ({core.KEY})"
        + (f", and the PC signing key ({core.SIGNER})" if os.path.isfile(core.SIGNER) else ""))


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
    # this machine's keys, not what a pull may bring; the signing key goes to another PC only
    # (a web session or a runner never runs `dc key join`: its keys come from the environment)
    signer = core.signer_pub() if core.has_signer() else None
    if signer and (team._ask("this also sends the PC signing key (what lets code run on your "
                             "machines): only to a PC of yours you are setting up now. "
                             "Type yes: ") or "").lower() != "yes":
        # a prompt (a web session's text, an agent) must not get it sent: only someone typing
        say("not sending the PC signing key (run `dc key add` in a terminal and type yes for "
            "that); the age key goes alone")
        signer = None
    back = _back(team._pub(core.KEY), signer)
    payload = _secret(core.read(core.KEY).decode()) + "\n"
    if signer:
        payload += core.read(core.SIGNER).decode().strip() + "\n"
    sealed = core.run([core.tool("age"), "-r", pub], input=payload.encode()).stdout
    core.write(os.path.join(d, did + ".age"), sealed)
    os.remove(os.path.join(d, did + ".pub"))
    core.commit_state(f"device add {did}", [DIR])
    say(f"sent. On the new machine, type this code: {back}")
