#!/bin/sh
# Claude Code web: hooks that `dc setup --web` (the environment's setup script) puts into
# ~/.claude/settings.json. The setup script cannot read the environment's variables
# (DC_GH_TOKEN, DC_AGE_KEY), the session can: so the state repo, the key and `dc claude pull`
# happen here, at SessionStart. The pull brings the stored settings and ~/.claude/tools/dc-hook.sh,
# which then does the rest (stop/end too).
D="$(cd "$(dirname "$0")" && pwd)"
HOOK="$HOME/.claude/tools/dc-hook.sh"
[ -f "$HOOK" ] || HOOK="$D/hooks/dc-hook.sh"   # nothing synced yet: devcloud's own
case "$1" in
  start)
    # the environment's cached image keeps the devcloud of its setup run: update it, but only
    # to a commit a PC vouched for with its signing key (the GitHub token alone can push to
    # devcloud); this copy checks it before any new code runs, and --ff-only refuses a rollback
    # (git writes new files, so this running script keeps reading its old copy)
    # what fails here is told to the session (one line each, with the fix): dc-hook.sh start reads
    # $BS into the context and removes it
    BS="$HOME/.claude/dc-boot-status"; mkdir -p "$HOME/.claude"; rm -f "$BS"
    note() { printf '%s\n' "$1" >>"$BS"; }
    last() { printf '%s\n' "$1" | tail -n 1 | tr -d '"\\' | cut -c1-200; }
    e=$(git -C "$D" fetch -q origin main </dev/null 2>&1 >/dev/null) || {
      case "$e" in
        *401*|*403*|*"Authentication failed"*|*"could not read Username"*)
          note "devcloud: git fetch failed ($(last "$e")): the GitHub token is likely expired or refused; on the PC run \`dc token web\`, then paste it into this environment's variables (\`dc web-env --copy\`)" ;;
        *) note "devcloud: git fetch failed ($(last "$e")): devcloud was not updated; check the network, the session's allowed domains and the token" ;;
      esac
    }
    o=$("$D/dc" setup </dev/null 2>&1); rc=$?
    [ -n "$o" ] && printf '%s\n' "$o" >&2
    [ $rc -eq 0 ] || note "devcloud: dc setup failed ($(last "$o")): is DC_GH_TOKEN in the environment's variables? Otherwise on the PC run \`dc token web\`, then paste it there (\`dc web-env --copy\`)"
    old=$(git -C "$D" rev-parse HEAD 2>/dev/null); new=$(git -C "$D" rev-parse FETCH_HEAD 2>/dev/null)
    if [ -n "$new" ] && [ "$new" != "$old" ]; then
      if "$D/dc" vouched devcloud "$new" </dev/null >&2; then
        git -C "$D" merge -q --ff-only "$new" </dev/null >&2 2>&1 && "$D/dc" setup </dev/null >&2
      else
        echo "dc: devcloud $new is not vouched for by a PC: staying on $old" >&2
        note "devcloud: staying on $(printf '%s' "$old" | cut -c1-7), the newer devcloud is not vouched for: on the PC, push devcloud from a PC session (dc vouches for it) so web sessions take it"
      fi
    fi
    o=$("$D/dc" claude pull --quiet </dev/null 2>&1); rc=$?
    [ -n "$o" ] && printf '%s\n' "$o" >&2
    if [ $rc -ne 0 ]; then   # the hook's own pull follows; this failure is kept for it to report
      { printf '%s %s\n' "$(date -u +%FT%TZ)" "pull"; printf '%s\n' "$o" | tail -n 20; } >"$HOME/.claude/dc-sync-error" 2>/dev/null
    fi
    [ -f "$HOME/.claude/tools/dc-hook.sh" ] && HOOK="$HOME/.claude/tools/dc-hook.sh"   # the pull may bring it
    [ -f "$HOOK" ] && exec sh "$HOOK" start
    cat >/dev/null ;;
  stop|end|prompt)
    [ -f "$HOOK" ] && exec sh "$HOOK" "$1"
    cat >/dev/null ;;
esac
exit 0
