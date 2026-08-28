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
bin_dir="${AGENT_PAGER_BIN:-$HOME/.local/bin}"

chmod +x "$wrapper"
mkdir -p "$bin_dir"

for agent in codex-pager claude-pager; do
  target="$bin_dir/$agent"
  # Refuse to clobber a non-symlink (only replace nothing or an existing symlink).
  if [[ -e "$target" && ! -L "$target" ]]; then
    echo "install: '$target' exists and is not a symlink; skipping (remove it first)" >&2
    continue
  fi
  ln -sf "$wrapper" "$target"
  echo "install: linked $target -> $wrapper"
done

echo
echo "Make sure this is on your PATH (add to ~/.zshrc if needed):"
echo "    export PATH=\"$bin_dir:\$PATH\""
echo
case ":$PATH:" in
  *":$bin_dir:"*) echo "OK: $bin_dir is already on your PATH." ;;
  *) echo "WARNING: $bin_dir is not on your PATH yet." ;;
esac
