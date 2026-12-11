<div align="center">

# devcloud

**One portable CLI that keeps projects working identically on every machine.**

[![ci](https://github.com/Trick230/devcloud/actions/workflows/ci.yml/badge.svg)](https://github.com/Trick230/devcloud/actions/workflows/ci.yml)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-0078d4)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

</div>

```console
$ dc run --each "./lls test pal" "./lls test tempo"
dc: run https://github.com/<owner>/LosslessSync/actions/runs/45930529415
--- run / ./lls test pal: success
  Ran 22 tests in 30.201s
  OK
  pal: PASS
--- run / ./lls test tempo: success
  Ran 22 tests in 79.941s
  OK
  tempo: PASS
dc: run succeeded (deleted from the Actions history; failed runs are kept)
```

<sub>Abridged: two test jobs run in parallel on GitHub Actions, started locally, in 2 minutes.</sub>

`dc` gives Windows and Linux PCs, cloud VMs, Claude Code web sessions and GitHub Actions
runners the same secrets, large files, agent configuration, and CPU and GPU jobs, with nothing
installed outside its own folder.

## Highlights

- **Encrypted secrets everywhere.** Each project's `.env` is age-encrypted in a private state
  repo and restored on any machine with one command.
- **Large files out of git.** Media and models live in Google Drive, tracked by a sha256
  manifest and verified on every pull.
- **Cloud CPU and GPU on demand.** `dc run` runs any command on GitHub Actions (parallel with
  `--each`); `dc gpu` runs a script on a free cloud GPU (Modal, then Kaggle).
- **Agent setup that follows you.** Claude Code configuration, memory and hand-offs sync
  between PCs and web sessions, with a warning when two sessions work on the same project.
- **Teams.** An organisation's members share its projects' secrets, Drive files and agent
  memory through a team state repo with its own key. Each agent knows what the others are
  working on before every message. Members join by invite, so no key is copied by hand.
  Personal settings and secrets stay personal.
- **Clean by default.** Successful jobs leave no Actions history; `dc gc` trims the rest.
- **Self-contained.** uv, Python, age, gh and rclone are pinned by sha256 into `.dc/`; only
  `git` and `bash` come from the system.

## Installation

**One command on a new machine** installs what is missing, clones devcloud and runs `dc setup`.

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/Trick230/devcloud/main/bootstrap.ps1 | iex
```

Optionally, before it: `$env:DC_DIR = 'D:\Projects'` (the folder for devcloud and the projects;
default: your home folder).

Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/Trick230/devcloud/main/bootstrap.sh | sh
```

or `sh bootstrap.sh DIR` from a clone (DIR: the folder for devcloud and the projects).

Windows installs git and PowerShell 7 with winget, and Claude Code, when they are missing. Linux
installs Claude Code when it is missing; git must already be there. Both clone devcloud into
`DIR/devcloud`, remember the projects folder as `CLAUDE_PROJECTS_DIR` when DIR is not the home
folder, and run `dc setup`.

Or by hand. devcloud works for the owner of its own GitHub copy (your `<you>/devcloud-state`, and the
jobs' workflow comes from `<you>/devcloud`). Clone this repository or your fork; on a clone of
someone else's, `dc setup` offers the fork, points `origin` at it and sets its Actions permissions (a fork
may still show workflows off on its Actions page: turn them on there).

```sh
git clone https://github.com/<owner>/devcloud && cd devcloud
./dc setup          # Windows: .\dc setup
```

`dc setup` fetches the tools, signs in to GitHub, clones the state repo, sets up the age
key and installs the Claude Code hooks (sync at start and end, team news on each prompt; other
settings and hooks are kept, a replaced file keeps a `.bak`). The first machine creates the key. On every other machine, `dc setup` asks for it from one
that has it: it shows a code, `dc key add CODE` there sends the key sealed to this machine
and shows a code back, which this machine checks (`dc key join` does it again later). Windows or Linux, x64 or ARM64.

Before it installs the hooks, `dc setup` (and `dc clone`) clones the registered projects missing
on this machine, each into its recorded path, else `CLAUDE_PROJECTS_DIR`, else the folder devcloud
lives in (unless that is the home folder), else `~/Projects`. A clone of the same repo already
there is adopted, not cloned again. It pulls the `.env` of each project it cloned, and the Claude
setup (agents, settings, memory) before the hooks, so the first Claude Code session starts ready. Still manual: the
GitHub sign-in, the age key from a machine that has it (`dc key add CODE`), and signing in to
Claude Code once.

```console
$ dc check
platform : windows-x64
tools    : age: yes, gh: yes, rclone: yes
github   : token yes, expires 2027-02-24
age key  : yes
drive    : yes
```

## Usage

```sh
dc secrets push | pull           # the project's .env <-> encrypted state repo
dc drive push media/             # project files -> Drive, recorded in the manifest
dc drive pull                    # everything in the manifest, verified by sha256
dc claude pull | push            # agent configuration and memory (the hooks run these)
dc clone                         # clones the registered projects missing here, with their .env and agent files
dc hooks                         # installs or updates the Claude Code hooks
dc init                          # a project ready for jobs: workflow committed, pushed (asks), .env stored, secret set
dc run -- ./lls test all         # one job on GitHub Actions
dc run --in refs:in --out out:results -- ./lls batch in out   # files in and out via Drive
dc gpu gpu/separate.json --in src.flac --out stems/           # one job on a cloud GPU
dc gc --all                      # trim the Actions history of every project
dc team join ORG [TEAMCODE]      # join a team: a request and your code, then the invite
dc team add ORG LOGIN CODE       # a member answers it, and prints the team's code
```

Every command group, accounts, and the Claude Code web environment setup:
**[docs/GUIDE.md](docs/GUIDE.md)**, or `dc help`.

## How it works

1. **State repo:** a private `<owner>/devcloud-state` holds the encrypted secrets, Drive
   manifests, agent files and session claims; every machine clones it into `.dc/state`. An
   organisation's repos use its team's `<org>/devcloud-state` instead, once the machine joined.
2. **Hooks:** Claude Code session hooks pull the state at start, push it after every answer,
   and tell the PC's agent about a web session's new `claude/*` work, which you read and
   merge (never merged by itself). In a team project they also
   pull before each message and pass the other members' news to the agent. A failed sync is
   kept in `~/.claude/dc-sync-error` and shown at the next session start. In a web session, a
   failed push at Stop is retried once, then shown; startup failures reach Claude's context
   with their fix.
3. **Jobs:** `dc init` adds a workflow that calls devcloud's reusable `run.yml`; `dc run`
   dispatches it on the pushed commit, with the project's secrets in one Actions secret.
4. **GPU:** a job spec (`JOB.json`) names the script and its inputs; `dc gpu` tries Modal, then
   Kaggle, then prints manual Colab steps. A failing script stops at the first provider, and
   nothing of the job stays on Kaggle. From a sandbox that cannot reach them (a Claude Code
   web session), the job is relayed through a `dc run` job, with its files via Drive.

## Security

- The age key is the only long-lived secret on a machine; `dc key rotate` replaces it and
  re-encrypts everything. Secrets are encrypted to that one key only: a second key added to
  `recipients.txt` in the state repo stops `dc` instead of receiving them.
- The GitHub token should be fine-grained and limited to the needed repos: `dc setup` offers one
  after the browser sign-in, and `dc token` makes a new one through a pre-filled GitHub page
  (`dc token web` and `dc token state` for the web sessions' ones). `dc check` shows its
  expiry, and sessions warn from 14 days before it. A web session cannot ask GitHub about its
  own short-lived token, so it warns from the web tokens' expiry dates that a PC keeps in the
  state. Web sessions get two narrower tokens: one for the projects
  and devcloud (Contents read, Actions and Secrets read/write) and one for the state repo only.
- Code is vouched for: a web session fast-forwards devcloud only to commits a PC signed (with
  its own signing key, `.dc/pc-signer`, which never goes to a web session; the environment
  pins its public half in `DC_PC_SIGNER`). The PC never merges a web session's `claude/*`
  branch by itself: its agent shows you the commits, and they come in only with your OK (one
  the session did not vouch for is flagged as pushed with the token alone). A leaked token or
  a compromised web session cannot push code that then runs on a machine unread.
- Recommended: a branch ruleset on each repo's main branch (no force-push, no deletion).
- A project's Actions secret holds only the global groups it names in `DC_GLOBAL`. Workflows
  from forks never get it.
- Logs and artifacts of a public repo are public: copyrighted data moves only through Drive.
  Artifacts are kept for one day, and every line of a secret is masked in the log.
- `dc drive push` of a folder never takes `.env` files, keys, `.git/` or tool folders, and
  `dc drive pull` never writes them.
- `dc claude pull` writes only the paths `dc claude push` stores, and names every hook, tool
  or settings file it brings. Every file (hooks, CLAUDE.md, memory) is applied only when a
  machine holding the age key stored it, so the GitHub token alone cannot plant one;
  `dc trust` signs what is stored after you have read it. Hooks, tools and settings also need
  the PC signing key (so does everything but plain notes: scripts, `web-setup.sh`): one a
  web session stores (the age key alone) is not applied on a PC or in another web session
  until you read it and run `dc trust` on the PC. A web environment without `DC_PC_SIGNER`
  takes no such code and no devcloud update. Stored `.env` files are signed too: age lets
  anyone with the public key encrypt one. Not covered: someone with the age key can put back
  an older file a PC once signed, and a second PC that has not yet seen the signing key (run
  `dc key join` there first) trusts the age key alone. `dc key add` sends the signing key only
  when you type yes in a terminal.
- The GitHub token goes to github.com only. Workflows run with a read-only `GITHUB_TOKEN`
  that is not left in the checkout, actions are pinned to commits, and the runner's `.env` is
  deleted before outputs upload.
- Drive access uses the `drive.file` scope: `dc` sees only the files it uploaded itself.
- A team has its own repo and key; personal secrets, `~/.claude` and settings never go there.
  Only the organisation's own repos use the team by themselves (in a web session, only with
  its key in the environment). A `.devcloud.json` in another repo takes effect only after
  `dc team bind` there, so a cloned repo cannot send your memory to someone else's team.
- A new member gets the team key in an invite encrypted to their own age key. Two codes (80
  bits of each public key's hash) pass directly between the newcomer and the member who
  invites them. Someone who can write the state repo can neither take the key nor swap in a
  team key of their own. Everyone holding the team key reads everything the team stores:
  when a member leaves, `dc key rotate --team ORG` and remove their repo access.
- A team's shared memory files and live notes reach every member's agent: trust them like a
  colleague's code, since a member can write instructions there (prompt injection). The agent
  is told they are a colleague's notes, not your instructions; the memory index (`MEMORY.md`,
  which Claude Code loads as your own memory), agent files and files that run code (hooks,
  scripts, settings) are never shared.
- On Windows, `.dc/` and the projects' `.env` files are readable by your user only (`dc setup`
  fixes older ones). Web boot reports have tokens, keys and `.env` values masked before they
  are stored.

## Development

```sh
./dc test                # unit tests
```

| Path | Contents |
| --- | --- |
| `dc`, `dc.cmd`, `dc.py` | launchers (Linux and Git Bash, Windows) and the entry point |
| `devcloud/` | core, secrets, drive, claude, session, team, account, run, gpu and web modules |
| `templates/dc.yml` | the per-project workflow written by `dc init` |
| `.github/workflows/` | `ci.yml` (tests on four platforms), `run.yml` (the reusable job runner) |
| `web-boot.sh` | session hook entry point in Claude Code web sessions |

CI runs the tests on Linux and Windows, x64 and ARM64, on every push.

## Limitations

- A GitHub Actions job runs at most 6 hours; longer work goes to a web session (`dc brief`).
- Colab has no API: the last GPU fallback is manual.
- `dc claude` propagates deletions only in the personal state, and only with proof: the file
  was in sync at the same local path, its folder is still there, a project's checkout marks it
  in `.git/info/exclude`, the deletion is the file's last state commit, and code is removed
  from the state only by a PC. More than 5 at once are all skipped, and so are all of a project's agent files vanishing at
  once (e.g. `git clean -fdx`): they come back from the state. Team states never delete.
- A file changed on two machines leaves the other copy as `<name>.dc-remote`: merge it into
  the file and delete it, and the next push stores your version. Lines that were only added to
  memory (and, in the personal state, to CLAUDE.md) merge by themselves; for any other change,
  the agent is asked to merge the copy. A moved or recloned project gets its agent files back
  from the state.
- A web sandbox's conflict copy is kept in the state as `<name>.dc-remote-web`; a PC shows it
  as `<name>.dc-remote` and never applies it.
- If a state repo rebase stops on a conflict, the state is reset to the remote, the local
  version is kept in a `refs/dc-backup/<timestamp>` ref, and the next `dc claude push` stores
  the lost files again.
- A Claude Code web session reaches only the repos it was started with, and its GitHub proxy
  refuses Actions secret writes: run `dc secrets gh` on a PC.

## Acknowledgements

[age](https://github.com/FiloSottile/age), [rclone](https://rclone.org),
[GitHub CLI](https://cli.github.com), [uv](https://github.com/astral-sh/uv),
[Modal](https://modal.com) and [Kaggle](https://www.kaggle.com).

## License

Released under the [MIT License](LICENSE).
