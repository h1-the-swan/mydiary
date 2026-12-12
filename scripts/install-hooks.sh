#!/usr/bin/env bash
#
# Install the repo's git hooks. Run once, from any checkout.
#
# .git/hooks/ is shared by every worktree, so this writes a stub there rather
# than a symlink: the stub runs scripts/hooks/<name> from the primary checkout,
# falls back to the current checkout's copy, and does nothing when neither has
# it (a branch cut before the hook existed). core.hooksPath is left unset on
# purpose, so any other hook already in .git/hooks/ keeps working.

set -euo pipefail

hooks_dir="$(git rev-parse --path-format=absolute --git-common-dir)/hooks"
marker="# installed by scripts/install-hooks.sh"

if [[ -n "$(git config core.hooksPath || true)" ]]; then
  echo "core.hooksPath is set, so git ignores $hooks_dir; unset it first" >&2
  exit 1
fi

for name in pre-commit; do
  target="$hooks_dir/$name"
  if [[ -e "$target" ]] && ! grep -qF "$marker" "$target"; then
    echo "$target exists and wasn't installed by this script; leaving it" >&2
    exit 1
  fi
  cat >"$target" <<EOF
#!/bin/sh
$marker
primary="\$(dirname "\$(git rev-parse --path-format=absolute --git-common-dir)")"
for hook in "\$primary/scripts/hooks/$name" "\$(git rev-parse --show-toplevel)/scripts/hooks/$name"; do
  [ -x "\$hook" ] && exec "\$hook" "\$@"
done
exit 0
EOF
  chmod +x "$target"
  echo "installed $target"
done
