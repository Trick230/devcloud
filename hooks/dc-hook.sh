#!/bin/sh
# After any change here: test it with fake sessions and a stub dc (test_hooks.sh, where present).
# devcloud hooks for Claude Code (Linux, Claude Code web, and Windows through Git Bash):
#   start  dc claude pull, dc session start (web branches, another active session) (+ dc secrets pull in a web sandbox without .env), then handoff.sh start (a pending cloud hand-off goes into the context)
#   stop   handoff.sh (the Stop hook), then dc claude push + dc session beat: waited for in a web sandbox
#          (memory survives a sandbox that dies), in the background elsewhere (the reply is not held up)
#   end    dc claude push, dc session end, dc gc --all (the Actions history) in the background
#   push   dc claude push + dc session beat in the background (the Windows Stop hook: a PC switched off mid-session loses at most one reply)
#   prompt UserPromptSubmit, team projects only: dc session prompt (the other members' news into the context);
#          on a PC, a repo with no .devcloud.json whose owner is no joined team skips dc altogether
#   limit  StopFailure: log it; on a rate limit, a desktop notification with the next account (dc account next)
# dc lives in $DEVCLOUD, else the path dc setup wrote to ~/.devcloud-root, else ~/devcloud. The hand-off script ($H, POSIX sh) is optional. This file ships as devcloud's hooks/dc-hook.sh: dc setup
# installs it where there is none, `dc hooks` updates it (the old one kept as .bak).
# The body is one function: `dc claude pull` below may rewrite this very file, and sh reads a
# script as it runs it, so the whole body must be parsed before anything executes.
main() {
D="${DEVCLOUD:-$(head -n 1 "$HOME/.devcloud-root" 2>/dev/null | tr -d '\r')}"; D="${D:-$HOME/devcloud}"; [ -e "$D/dc" ] || D="$HOME/devcloud"
DC="$D/dc"
[ -n "$WINDIR" ] && [ -f "$D/dc.cmd" ] && DC="$D/dc.cmd"
H="$HOME/.claude/tools/handoff.sh"
input=$(cat)
sid=$(printf '%s' "$input" | sed -n 's/.*"session_id" *: *"\([^"]*\)".*/\1/p' | head -1)
# A failing dc leaves its last lines in ~/.claude/dc-sync-error (the start action reports it); dcsync_all removes
# it only when every call succeeded.
ERR="$HOME/.claude/dc-sync-error"
dcsync() {
  [ -f "$DC" ] || return 1
  o=$("$DC" claude "$1" --quiet </dev/null 2>&1); rc=$?
  [ $rc -eq 0 ] || { printf '%s %s\n' "$(date -u +%FT%TZ)" "$1"; printf '%s\n' "$o" | tail -n 20; } >"$ERR" 2>/dev/null
  return $rc
}
# The projects of this session: the working directory when it is a git repo; else (a web
# session with several repos starts in their parent, /home/user) every clone in it except
# devcloud's own state repo.
projects() {
  if git rev-parse --show-toplevel >/dev/null 2>&1; then git rev-parse --show-toplevel; return; fi
  for g in "$PWD"/*/.git; do
    [ -d "$g" ] || continue
    p=${g%/.git}
    case "$(git -C "$p" remote get-url origin 2>/dev/null)" in *devcloud-state*) continue ;; esac
    echo "$p"
  done
}
# dc session ACTION in every project of this session (prints only what the agent must know)
session_all() {
  [ -f "$DC" ] && [ -n "$sid" ] || return 0
  a=$1; shift
  if [ -z "$CLAUDE_CODE_REMOTE" ] || git rev-parse --show-toplevel >/dev/null 2>&1; then
    git rev-parse --show-toplevel >/dev/null 2>&1 && "$DC" session "$a" "$sid" "$@" </dev/null 2>/dev/null
    return 0
  fi
  for p in $(projects); do (cd "$p" && "$DC" session "$a" "$sid" "$@" </dev/null 2>/dev/null); done
}
# dcsync in every project (each brings or stores its .claude/, CLAUDE.md and memory)
dcsync_all() {
  ok=0
  if [ -z "$CLAUDE_CODE_REMOTE" ] || git rev-parse --show-toplevel >/dev/null 2>&1; then dcsync "$1" || ok=1
  else
    dcsync "$1" || ok=1
    for p in $(projects); do (cd "$p" && dcsync "$1") || ok=1; done
  fi
  [ $ok -eq 0 ] && rm -f "$ERR"
  return $ok
}
# A parent working directory keeps Claude's memory under its own slug: point it at the only
# project's memory, so the memory dc syncs is the one Claude reads and writes.
link_memory() {
  git rev-parse --show-toplevel >/dev/null 2>&1 && return
  set -- $(projects)
  [ $# -eq 1 ] || return
  base="$HOME/.claude/projects"
  own="$base/$(printf '%s' "$PWD" | sed 's#[^A-Za-z0-9]#-#g')/memory"
  proj="$base/$(printf '%s' "$1" | sed 's#[^A-Za-z0-9]#-#g')/memory"
  [ -e "$own" ] && return
  mkdir -p "$proj" "$(dirname "$own")" && ln -s "$proj" "$own"
}
# A repo whose state may be a team's (what dc's instance_for can pick on a PC): a .devcloud.json at
# its root, or an origin owned by an organisation whose team this machine joined. Anything else is
# personal, where `dc session prompt` has nothing to do.
team_repo() {
  [ -f "$1/.devcloud.json" ] && return 0
  owner=$(git -C "$1" remote get-url origin 2>/dev/null |
    sed -n -E 's#/$##; s#\.git$##; s#.*[/:]([^/:]+)/[^/]+$#\1#p' | tr 'A-Z' 'a-z')
  [ -n "$owner" ] && [ -d "$D/.dc/teams/$owner/state" ]
}
case "$1" in
  start)
    prev=""; [ -f "$ERR" ] && prev=$(printf '%s: %s' "$(head -n 1 "$ERR")" "$(tail -n 1 "$ERR" | cut -c1-300)")
    pulled=0; dcsync_all pull && pulled=1   # session start then reads the state without a second pull
    # this start's own failure, else the one an earlier push left (a good pull removes the file)
    [ -f "$ERR" ] && prev=$(printf '%s: %s' "$(head -n 1 "$ERR")" "$(tail -n 1 "$ERR" | cut -c1-300)")
    # web: the environment's state goes into the context (handoff.sh start), so the agent does not probe it
    if [ -n "$CLAUDE_CODE_REMOTE" ] && [ -f "$DC" ]; then
      link_memory
      chk=$("$DC" check </dev/null 2>&1 | head -12)
      fix=""
      case "$chk" in *"not cloned"*)
        fix="FIX: the session was not given the devcloud-state repo (its GitHub proxy answers 403). Tell the user in one line to start a session with it selected; do not work around it." ;;
      *)  # cloned, but the proxy may still refuse pushes (repo not attached): memory and reports would stay here
        git -C "$D/.dc/state" push -q --dry-run </dev/null >/dev/null 2>&1 ||
          fix="WARNING: this session cannot push to the devcloud-state repo (proxy 403: not attached), so memory and boot reports stay in this VM. Tell the user in one line, in your first reply, and ask whether to attach it (add_repo, write access) or to start sessions with it selected." ;;
      esac
      proj=""
      for p in $(projects); do
        n=$(basename "$p")
        # a web sandbox starts without the project's .env (the setup script runs before the clone)
        [ -f "$p/.env" ] || (cd "$p" && "$DC" secrets pull </dev/null >/dev/null 2>&1)
        envf=no; [ -f "$p/.env" ] && envf=yes
        line="project $n at $p: .env $envf"
        [ "$p" = "$PWD" ] || line="$line; the working directory is $PWD, so read $p/CLAUDE.md first and run the project's commands from $p"
        log="${TMPDIR:-/tmp}/dc-web-setup-$n.log"
        rm -f "$log.done"
        if [ -f "$p/.claude/web-setup.sh" ]; then   # the project's own setup, which needs the clone
          (cd "$p" && DC_PREP="$HOME/dc-prep/$n" nohup sh -c 'date +%s >"$1.start"; sh .claude/web-setup.sh >"$1" 2>&1; echo $? >"$1.done"; sh "$2" report "$1"' \
            sh "$log" "$0" </dev/null >/dev/null 2>&1 &)
          line="$line
  .claude/web-setup.sh is running in the background (log $log; its exit code lands in $log.done). Before the first command in $n, wait for $log.done (background until-loop or Monitor), then read only: tail -5 $log. Do not run the project's setup yourself."
        else
          (cd "$p" && nohup sh -c 'sleep 30; sh "$1" report' sh "$0" </dev/null >/dev/null 2>&1 &)
        fi
        proj="$proj$line
"
      done
      DC_STATUS="devcloud web session, set up by the SessionStart hook (trust this; do not re-probe dc):
$chk
$proj$fix"
      export DC_STATUS
    fi
    # web work into the PC's branch, and a warning when another session is active on the project
    src=$(printf '%s' "$input" | sed -n 's/.*"source" *: *"\([^"]*\)".*/\1/p' | head -1)
    sess=$([ $pulled = 1 ] && export DC_STATE_PULLED=1; session_all start --source "${src:-startup}")
    ( session_all claim </dev/null >/dev/null 2>&1 & )
    [ -n "$sess" ] && DC_STATUS="${DC_STATUS:+$DC_STATUS
}$sess" && export DC_STATUS
    # into DC_STATUS, not stdout: handoff.sh start puts it in its JSON (stdout must stay valid JSON)
    [ -n "$prev" ] && DC_STATUS="${DC_STATUS:+$DC_STATUS
}devcloud: last sync failed ($prev); full text in ~/.claude/dc-sync-error" && export DC_STATUS
    if [ -f "$H" ]; then printf '%s' "$input" | sh "$H" start
    elif [ -n "$DC_STATUS" ]; then printf '%s\n' "$DC_STATUS"   # no hand-off script: straight into the context
    fi ;;
  stop)  r=0; [ -f "$H" ] && { printf '%s' "$input" | sh "$H"; r=$?; }
         if [ -n "$CLAUDE_CODE_REMOTE" ]; then dcsync_all push; session_all beat >/dev/null
         else ( { dcsync_all push; session_all beat; } </dev/null >/dev/null 2>&1 & ); fi
         exit $r ;;
  end)   session_all end >/dev/null; dcsync_all push
         ( [ -f "$DC" ] && "$DC" gc --all </dev/null >/dev/null 2>&1 & ) ;;   # Actions history: dc gc
  prompt)   # a team project: the other members' news. Nothing to do (and no fork) without a team here
    [ -f "$DC" ] && [ -n "$sid" ] || exit 0
    set -- "$D"/.dc/teams/*/state
    [ -d "$1" ] || env | grep -q '^DC_TEAM_KEY_' || exit 0
    if [ -z "$CLAUDE_CODE_REMOTE" ] && top=$(git rev-parse --show-toplevel 2>/dev/null); then
      team_repo "$top" || exit 0   # a personal project: no dc start-up on every prompt
    fi
    session_all prompt ;;   # a web session in a parent folder: each of its repos
  push)  ( { dcsync_all push; session_all beat; } </dev/null >/dev/null 2>&1 & ) ;;   # Windows Stop hook: memory to the state repo after each reply, in the background
  limit)   # StopFailure: log the error (which type a usage limit really is); on a rate limit, a
           # desktop notification naming the next saved account (dc account)
    printf '%s %s\n' "$(date -u +%FT%TZ)" "$(printf '%s' "$input" | tr -d '\n' | cut -c1-600)" >>"$HOME/.claude/dc-stopfailure.log"
    case "$input" in *'"error":"rate_limit"'*|*'"error": "rate_limit"'*) ;; *) exit 0 ;; esac
    n=$("$DC" account next </dev/null 2>/dev/null)
    msg="Claude: usage limit."; [ -n "$n" ] && msg="$msg Switch: dc account use $n, then claude --resume"
    printf '{"terminalSequence":"\\u001b]9;%s\\u0007"}\n' "$msg" ;;
  report)   # web: the boot report into the state repo, read on the PC with `dc report`
    log="$2"; r="${TMPDIR:-/tmp}/dc-boot-report.txt"
    {
      echo "date      : $(date -u +%FT%TZ)"
      echo "devcloud  : $(git -C "$D" log -1 --format='%h %ci' 2>&1)"
      "$DC" check </dev/null 2>&1 | head -12
      echo ".env      : $([ -f .env ] && echo yes || echo no)"
      if [ -n "$log" ]; then
        echo "web-setup : exit $(cat "$log.done" 2>/dev/null), $(( $(date +%s) - $(cat "$log.start" 2>/dev/null || date +%s) )) s"
        tail -30 "$log"
      fi
      echo "--- hook errors (this VM's transcripts)"
      grep -h '"type":"hook_non_blocking_error"' "$HOME"/.claude/projects/*/*.jsonl 2>/dev/null | tail -3 | cut -c1-800
    } >"$r" 2>&1
    "$DC" report push "$r" </dev/null >/dev/null 2>&1 ;;
esac
}
main "$@"
