#!/usr/bin/env bash
#
# Install the codex-pager/claude-pager wrappers into ~/.local/bin (or $AGENT_PAGER_BIN).
#
# Creates symlinks named `codex-pager` and `claude-pager` pointing at
# agent-pager-wrapper. These sit ALONGSIDE the real `codex`/`claude` — they do
# not shadow them, so typing `claude` still runs the real claude. Just make sure
# $bin_dir is on your $PATH so `claude-pager`/`codex-pager` are found.

set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
wrapper="$here/agent-pager-wrapper"
notify="$here/agent-pager-notify"
bin_dir="${AGENT_PAGER_BIN:-$HOME/.local/bin}"

chmod +x "$wrapper" "$notify"
mkdir -p "$bin_dir"

# Symlink the launch wrappers (codex-pager/claude-pager) and the agent-agnostic
# turn-complete notifier (agent-pager-notify) into $bin_dir.
link() {
  local src="$1" target="$2"
  # Refuse to clobber a non-symlink (only replace nothing or an existing symlink).
  if [[ -e "$target" && ! -L "$target" ]]; then
    echo "install: '$target' exists and is not a symlink; skipping (remove it first)" >&2
    return
  fi
  ln -sf "$src" "$target"
  echo "install: linked $target -> $src"
}

for agent in codex-pager claude-pager; do
  link "$wrapper" "$bin_dir/$agent"
done
link "$notify" "$bin_dir/agent-pager-notify"

echo
echo "Make sure this is on your PATH (add to ~/.zshrc if needed):"
echo "    export PATH=\"$bin_dir:\$PATH\""
echo
case ":$PATH:" in
  *":$bin_dir:"*) echo "OK: $bin_dir is already on your PATH." ;;
  *) echo "WARNING: $bin_dir is not on your PATH yet." ;;
esac
