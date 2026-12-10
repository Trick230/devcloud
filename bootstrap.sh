#!/bin/sh
# One command on a new Linux/macOS machine: Claude Code, devcloud, then `dc setup`.
#   curl -fsSL https://raw.githubusercontent.com/Trick230/devcloud/main/bootstrap.sh | sh
#   sh bootstrap.sh [DIR]
# DIR (or $DC_DIR) holds devcloud and the projects (default $HOME); $DC_REPO is OWNER/REPO.
set -e
DIR="${1:-${DC_DIR:-$HOME}}"
REPO="${DC_REPO:-Trick230/devcloud}"
mkdir -p "$DIR" && DIR=$(cd "$DIR" && pwd)

if command -v git >/dev/null 2>&1; then echo "git: present"
else
    echo "git is missing: install it with your package manager (apt, dnf, pacman, brew...), then rerun" >&2
    exit 1
fi

export PATH="$HOME/.local/bin:$PATH"
if command -v claude >/dev/null 2>&1; then echo "claude: present"
else
    echo "claude: installing"
    curl -fsSL https://claude.ai/install.sh | bash
    command -v claude >/dev/null 2>&1 || { echo "claude did not install: see https://claude.ai/install.sh, then rerun" >&2; exit 1; }
fi

DC="$DIR/devcloud"
if [ -d "$DC/.git" ]; then
    echo "devcloud: updating $DC"
    git -C "$DC" pull --ff-only
else
    echo "devcloud: cloning into $DC"
    git clone "https://github.com/$REPO" "$DC"
fi

if [ "$DIR" != "$(cd "$HOME" && pwd)" ]; then
    echo "CLAUDE_PROJECTS_DIR=$DIR"
    LINE="export CLAUDE_PROJECTS_DIR=\"$DIR\""
    grep -qsF "$LINE" "$HOME/.bashrc" || echo "$LINE" >> "$HOME/.bashrc"
    export CLAUDE_PROJECTS_DIR="$DIR"
fi

echo "dc setup"
if [ -r /dev/tty ]; then
    "$DC/dc" setup </dev/tty
else
    echo "no terminal for the sign-in: run: $DC/dc setup" >&2
    exit 1
fi

if [ -f "$HOME/.claude/tools/launchers.sh" ] && ! grep -qsF "tools/launchers.sh" "$HOME/.bashrc"; then
    echo "launchers: adding to ~/.bashrc"
    printf '\n# Claude Code launchers (devcloud)\n. ~/.claude/tools/launchers.sh\n' >> "$HOME/.bashrc"
fi

echo "Done. Open a new terminal and run claude (sign in once)."
