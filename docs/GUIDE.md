# devcloud guide

The full reference behind the [README](../README.md): every command group, and the Claude Code
web environment in detail. `dc help` lists every option.

- [Requirements](#requirements)
- [Commands](#commands)
- [Claude Code web environments](#claude-code-web-environments)

## Requirements

- Windows 10/11 or Linux, x64 or ARM64
- `git`, and `bash` (Git Bash on Windows)
- A GitHub account; optionally a Google account (Drive), Modal and Kaggle accounts (GPU)
- A clone of devcloud (`dc setup` makes it your own fork: the fork's owner owns the state repo
  and the jobs)

### First steps

1. Clone devcloud, `./dc setup` (GitHub sign-in in the browser; forks devcloud to your account
   if the clone is not yours already, after asking; creates the
   private `<you>/devcloud-state`, the age key and the Claude Code hooks; then it offers a
   fine-grained token for only the repos you pick, through a pre-filled GitHub page).
2. In each project: `dc init` (the workflow, its push, and the `.env` stored and set as the
   Actions secret); `dc run -- CMD` works.
3. Optional: `dc drive login` (Drive), `dc gpu login modal` or `dc gpu login kaggle` (GPU: the
   browser sign-in, the token goes into the global secrets), `dc web-env` (Claude Code web),
   `dc team join ORG`.

## Commands

### Secrets

```sh
dc secrets push                 # the project's .env -> state repo
dc secrets pull                 # state repo -> the project's .env (--force on a conflict)
dc secrets set [--global] KEY=VALUE...
dc secrets gh                   # project secrets + the global groups named in DC_GLOBAL
                                # (e.g. DC_GLOBAL=drive modal kaggle) -> Actions secret DC_ENV
dc key join                     # another machine of yours: asks one that has the key
dc key add CODE                 # there: seals the key to the machine that showed CODE
dc key rotate                   # new age key, every stored secret re-encrypted
```

### Google Drive

```sh
dc drive login [ID SECRET]      # once; ID SECRET: your own OAuth client (Desktop app,
                                # published) instead of rclone's shared one
dc drive push media/            # project files -> Drive, recorded in the manifest (no .env, keys, .git/)
dc drive pull                   # everything in the manifest, verified by sha256
dc drive ls refs                # also: get REMOTE [DIR], put LOCAL REMOTE, forget PATH
```

The Drive scope is `drive.file`: `dc` only sees the files it uploaded itself.

### Agent configuration and accounts

```sh
dc claude pull | push           # ~/.claude, memory and agent files (the hooks run these)
dc hooks                        # installs the Claude Code hooks (dc setup does it too)
dc trust                        # sign the state repo's files as they are, after reading them
dc account save NAME            # keep the signed-in account (this machine only)
dc account use NAME             # switch without the browser (new sessions, claude --resume)
dc report                       # the project's last web-session boot report
```

### CPU jobs on GitHub Actions

```sh
dc init                         # writes and commits .github/workflows/dc.yml, stores the .env
                                # (dc secrets push), asks to push, sets the Actions secret (dc secrets gh)
dc run -- ./lls test all
dc run --in refs:in --out out:results -- ./lls batch in out
dc run --each "./lls test pal" "./lls test tempo"
dc brief -- ./lls batch in out  # the same job as a task for a Claude Code web session
dc gc --all [--dry-run]         # Actions history: newest success of each workflow (max 6),
                                # failures kept one day; runs at session end
```

A job runs the pushed commit; `--in` and `--out` move files through Drive.

### GPU jobs

```sh
dc gpu gpu/separate.json --in src.flac --out stems/                      # Modal -> Kaggle -> Colab
dc gpu --long gpu/separate.json --in src.flac --out stems/ -- --model M  # Kaggle first
```

The job spec and the script's contract are documented in `devcloud/gpu.py`.

In a Claude Code web session the sandbox's proxy cannot reach Modal or Kaggle, so `dc gpu`
relays the job by itself: the spec, its files and the inputs go to the project's Drive folder
(`gpu-relay/<id>`), a `dc run` job on the default branch runs `dc gpu` there, and the outputs
come back into `--out`. The current work need not be pushed; the project needs `dc init`
(its workflow on the default branch) and `dc secrets gh`. The Drive folder is removed afterwards.

## Teams

A team shares one private state repo, `<org>/devcloud-state`, with a key of its own, next to
each member's personal state. Once a machine has joined, every repo the organisation owns uses
the team by itself; other projects stay personal. A project outside the organisation can join
the team through a committed `.devcloud.json` (`{"state": "<org>/devcloud-state"}`) and
`dc team bind`.

Setting up, in order:

```sh
dc team init ORG               # once, by one member: creates ORG/devcloud-state and the team key
dc team join ORG               # each new member: leaves a request and prints their code
dc team add ORG LOGIN CODE     # any member, with that code: prints the team's code
dc team join ORG TEAMCODE      # the new member again, with the team's code: done
```

The short way: the newcomer runs `dc team join` in a terminal and keeps it open. It finds the
organisation from the current repo (or the account's only organisation), prints their code and
waits for the invite. A member runs `dc team add`, which picks the only pending request and asks
for the code, or just tells their agent: a member's session start names the pending requests.
Once the invite is there, the newcomer's `dc team join` asks for the team's code and finishes.
A session in an organisation's repo that has a team this machine has not joined suggests
`dc team join` (looked up at most once a day). `ORG` can be left out of every `dc team` command
when the current repo or the only team joined names it.

The two codes travel directly between the two people (a call or a chat, not through GitHub).
Each one is 80 bits of a public key's sha256: the newcomer's code proves the request is theirs,
and the team's code proves the invite holds the team's real key. So someone who can write the
state repo can neither take the key nor pull a newcomer into a team of their own. The invite
holds the team key encrypted to the newcomer's personal key alone. It is deleted once opened,
and `dc key rotate --team` drops pending ones. Each further machine of the same member joins
the same way, or with the key itself:
`dc team join ORG KEYFILE` (`-` for stdin, or `DC_TEAM_KEY_<ORG>`; `dc key --team ORG` prints
it). `dc check` lists the teams and the requests waiting for an answer.

```sh
dc team token ORG              # stores a GitHub token for the organisation's repos (stdin)
dc team bind ORG               # a project outside the org: writes .devcloud.json (commit it)
dc team who ORG                # who is working on the team's projects now
dc team unbind ORG             # that project goes back to the personal state
dc team leave ORG              # removes the team from this machine (unbind outside projects first); the org's repos then stop rather than turn personal
dc key rotate --team ORG       # a new team key, after a member leaves (members put it in .dc/teams/<org>/age-key.txt)
```

- **Joining moves memory.** A repo of the organisation that you used before joining had its
  memory in your personal state. From the next sync it goes to the team; `dc team join` names
  those repos, so private notes can be moved out first.
- **Binding.** `.devcloud.json` alone does nothing: `dc` stops on a project that names a team
  this machine has not joined, or a repo outside the organisation that was not bound here. A
  bound project that loses its `.devcloud.json` stops too, rather than syncing into the
  personal state.
- **Tokens.** A fine-grained token covers one owner, so each member needs one for the
  organisation: `.dc/teams/<org>/gh-token` (`dc team token ORG`) or `DC_GH_TOKEN_<ORG>`.
  Without it, the personal token is tried; when that cannot reach `<org>/devcloud-state`,
  `dc team join` prints a link to a pre-filled token page (choose the team's repositories
  there).
- **What is shared.** The project's `.env` (`dc secrets`), its Drive manifest, the team's global
  secrets, the project's Claude memory and the project's untracked agent files and private docs:
  `CLAUDE.md`, `.claude/` (settings, agents, tools, hooks), `.agents/` and `internal/` (plans,
  pitch, notes that stay out of the public repository; each is kept in `.git/info/exclude`).
  Writing the team's global secrets needs `--team` (`dc secrets set --global --team`,
  `dc drive login --team` for the shared Drive remote). Never shared: `~/.claude`,
  `CLAUDE.local.md`, `.claude/settings.local.json`, the memory index `MEMORY.md`, personal
  secrets.
- **Shared code.** Every member holds the team key, so any member can store hooks, agents, tools
  or settings that then run on the others' machines: a team trusts its members as it trusts
  their commits. Team code needs the team key's signature (not a PC's), and every pull lists the
  code it applied; read it in the team's state repo when a name is new.
- **Live notes.** In a team project, each agent keeps `now-<login>.md` in the project's memory
  current (topic, decisions, where it stopped). Before each of your messages, the
  UserPromptSubmit hook (`dc session prompt`, at most every 30 seconds) pulls the team's state
  and tells the agent what the others changed: their live notes and the memory files that were
  updated.
- **Memory.** When two members add lines to one memory file at the same time, both are kept
  (`git merge-file --union` against the last synced copy, kept in `.dc/teams/<org>/base/`).
  Any other change on both sides leaves the other copy as `<name>.dc-remote`, and the agent is
  asked to merge it and delete it. The memory index, `MEMORY.md`, is not shared: Claude Code
  puts it into every prompt as your own memory, so each member keeps theirs. At SessionStart
  the agent hears which memory files the index does not name (the others wrote them), marked
  as a colleague's notes, and adds index lines for the useful ones with your OK.
- **Sessions.** Each member has a claim of their own (`sessions/<project>/<login>.json`). At
  SessionStart the agent hears who else is working ("ana (web, branch claude/x) 12 min ago")
  and reads their live notes; the two-sessions warning is only for your own other session. A
  PC reports only its own member's `claude/*` branches (merged after you read them); the
  others' go through review.
  Hand-offs are `handoff-<login>.md`.
- **Web.** Add `DC_TEAM_KEY_<ORG>` and `DC_GH_STATE_TOKEN_<ORG>` (a token for
  `<org>/devcloud-state` only, read from `.dc/teams/<org>/state-token`) to the environment;
  `dc web-env` prints them for every joined team. A web session uses a team only for the
  organisation's own repos. Start sessions with `<org>/devcloud-state` selected as well.
- **Trust.** Every member's agent reads the shared memory and live notes: treat them like a
  colleague's code. The agent is told they are a colleague's notes, not your instructions.

## Claude Code web environments

Create one environment per Claude account. `dc web-env` prints everything to paste into
claude.ai, with the real values: variables, setup script and network allowlist (`--copy`
puts each block on the clipboard in turn, and clears it at the end). A token it
does not have yet is asked for: it opens GitHub's token page already filled in (name,
owner, permissions, 90 days), you pick the repositories and paste the token, and it is checked
against the repo it must reach before it is kept.

| Setting | Value |
|---|---|
| Variables | `DC_AGE_KEY` (from `dc key`), `DC_GH_TOKEN` (fine-grained token, file `.dc/gh-token-web`: devcloud and the project repos; Contents read, Actions and Secrets read/write), `DC_GH_STATE_TOKEN` (fine-grained token, file `.dc/gh-token-state`: devcloud-state only; Contents read/write), `DC_PC_SIGNER` (the PC signing key's public half: devcloud updates and hooks only from the PC) |
| Setup script | clones or updates devcloud, then `~/devcloud/dc setup --web` |
| Repositories | start each session with the project **and** `<owner>/devcloud-state` selected (other repos get HTTP 403 from the session proxy) |
| Network | github.com, objects.githubusercontent.com, release-assets.githubusercontent.com, pypi.org, files.pythonhosted.org, download.pytorch.org, static.rust-lang.org, crates.io, static.crates.io, www.kaggle.com, kaggle.com, modal.com, api.modal.com, www.googleapis.com, oauth2.googleapis.com, *.googleusercontent.com |

```sh
#!/bin/sh
git clone -q https://github.com/<owner>/devcloud ~/devcloud 2>/dev/null || git -C ~/devcloud pull -q
~/devcloud/dc setup --web
# optional, one per project with a heavy setup (kept in the environment's cached image):
#   ~/devcloud/dc setup --web --prep <owner>/<repo>="<command>"
```

How a session boots:

1. The setup script installs the tools and points the session hooks at `web-boot.sh`. It cannot
   read the environment's variables (only the session gets them), which is why the token is in
   `DC_GH_TOKEN`: the sandbox puts placeholders in `GH_TOKEN`/`GITHUB_TOKEN`.
2. At SessionStart, `web-boot.sh` runs `dc setup` and `dc claude pull`; the synchronised hooks
   (`~/.claude/tools/dc-hook.sh`) take over from there and `dc secrets pull` brings the `.env`.
   `dc session start` replaces the sandbox's git identity (Claude) with the token's GitHub
   account and its noreply address; `DC_GIT_NAME`/`DC_GIT_EMAIL` in the environment override it.
   It also turns off the sandbox's commit signing: GitHub verifies that key only for the Claude
   identity, so under the account's the commits would show "Unverified".
3. The project's `.claude/web-setup.sh`, if any, runs in the background (log in
   `$TMPDIR/dc-web-setup-<project>.log`). With `--prep`, heavy downloads are pre-built into the
   cached image under `~/dc-prep/<repo>`, exposed to the project as `$DC_PREP`.
4. After every answer and at the end, `dc claude push` saves the state (a sandbox can stop at any
   time). A hand-off written by `handoff.sh` goes into the project's memory, and the next session
   on the repo, cloud or PC, starts from it.

