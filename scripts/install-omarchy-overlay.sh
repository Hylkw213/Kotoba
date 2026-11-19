#!/usr/bin/env bash
# Install (or remove) Kotoba's Omarchy screen-overlay plugin.
#
# - symlinks integrations/omarchy/kotoba.overlay into the Omarchy user plugin
#   dir ($HOME/.config/omarchy/plugins/kotoba.overlay), so `git pull` updates it
# - adds {"id": "kotoba.overlay"} to the `plugins` array of
#   $HOME/.config/omarchy/shell.json, which is what enables a third-party plugin
#   (the file is backed up first, with a timestamp suffix)
#
# Idempotent. `--uninstall` undoes both. Then toggle "Show text overlay on
# screen" in Kotoba's Settings. See integrations/omarchy/kotoba.overlay/README.md.
set -euo pipefail

PLUGIN_ID="kotoba.overlay"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$REPO_DIR/integrations/omarchy/$PLUGIN_ID"
CONFIG_DIR="${HOME}/.config/omarchy"
LINK="$CONFIG_DIR/plugins/$PLUGIN_ID"
SHELL_JSON="$CONFIG_DIR/shell.json"

usage() {
  echo "Usage: $(basename "$0") [--uninstall | --help]"
}

# Add (add=1) or remove (add=0) our entry in shell.json's plugins[].
edit_shell_json() {
  local add="$1"
  if [[ ! -f "$SHELL_JSON" ]]; then
    if [[ "$add" == 1 ]]; then
      echo "No $SHELL_JSON; is Omarchy's shell set up?" >&2
      return 1
    fi
    return 0
  fi
  local tmp
  tmp="$(mktemp "$SHELL_JSON.XXXXXX")"
  if command -v jq >/dev/null 2>&1; then
    jq --arg id "$PLUGIN_ID" --argjson add "$add" '
      (.plugins // []) as $p
      | .plugins = ($p | map(select(((type == "object") and (.id == $id)) | not))
                       + (if $add == 1 then [{id: $id}] else [] end))' \
      "$SHELL_JSON" >"$tmp"
  else
    python3 - "$SHELL_JSON" "$PLUGIN_ID" "$add" >"$tmp" <<'PY'
import json, sys
path, pid, add = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
cfg = json.load(open(path))
plugins = [p for p in cfg.get("plugins") or [] if not (isinstance(p, dict) and p.get("id") == pid)]
if add:
    plugins.append({"id": pid})
cfg["plugins"] = plugins
json.dump(cfg, sys.stdout, indent=2)
print()
PY
  fi
  # Only touch (and back up) the real file when the content changes.
  if cmp -s "$tmp" "$SHELL_JSON"; then
    rm -f "$tmp"
    echo "shell.json already up to date"
    return 0
  fi
  cp -p "$SHELL_JSON" "$SHELL_JSON.bak.$(date +%Y%m%d-%H%M%S)"
  cat "$tmp" >"$SHELL_JSON" # keep the file's inode/permissions
  rm -f "$tmp"
  echo "updated $SHELL_JSON (backup alongside)"
}

case "${1:-}" in
  "") ;;
  --uninstall)
    if [[ -L "$LINK" ]]; then
      rm "$LINK"
      echo "removed $LINK"
    fi
    edit_shell_json 0
    echo "Done. Run: omarchy-shell shell rescanPlugins   (or restart the shell)"
    exit 0
    ;;
  -h | --help)
    usage
    exit 0
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac

[[ -d "$SRC" ]] || {
  echo "Plugin source missing: $SRC" >&2
  exit 1
}
mkdir -p "$CONFIG_DIR/plugins"
if [[ -e "$LINK" && ! -L "$LINK" ]]; then
  echo "$LINK exists and is not a symlink; remove it first." >&2
  exit 1
fi
ln -sfn "$SRC" "$LINK"
echo "linked $LINK -> $SRC"
edit_shell_json 1
echo "Done. Run: omarchy-shell shell rescanPlugins   (or restart the shell)"
echo "Then enable \"Show text overlay on screen\" in Kotoba's Settings."
