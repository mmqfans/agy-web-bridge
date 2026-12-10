#!/usr/bin/env bash
# Stop agy-web-bridge background services and optionally clean temporary worktrees.
# Usage: ./stop_web_bridge.sh [--tunnel-only] [--clean-worktrees]

set -euo pipefail

TUNNEL_ONLY=false
CLEAN_WORKTREES=false
for arg in "$@"; do
  case "$arg" in
    --tunnel-only) TUNNEL_ONLY=true ;;
    --clean-worktrees) CLEAN_WORKTREES=true ;;
    *) echo "Unknown flag: $arg" >&2; exit 1 ;;
  esac
done

PID_DIR="$HOME/.agy-web-bridge/pids"
WORKTREE_ROOT="${AGY_WEB_WORKTREE_ROOT:-$HOME/.agy-web-bridge/worktrees}"
TMP_ROOT="$HOME/.agy-web-bridge/tmp"

stop_pidfile() {
  local name="$1"
  local file="$PID_DIR/$name.pid"
  if [[ -f "$file" ]]; then
    local pid
    pid="$(cat "$file")"
    if [[ "$pid" =~ ^[0-9]+$ ]] && kill -0 "$pid" 2>/dev/null; then
      # Guard against PID reuse: verify process command matches expected service name
      if ps -p "$pid" -o args= 2>/dev/null | grep -Fq "$name"; then
        echo "[STOP] Stopping $name (PID $pid)"
        kill "$pid" 2>/dev/null || true
      else
        echo "[SKIP] PID $pid does not match $name (possible PID reuse); removing stale pidfile"
      fi
    fi
    rm -f "$file"
  fi
}

stop_pidfile "cloudflared"
stop_pidfile "gemlatch"

if [[ "$TUNNEL_ONLY" == "false" ]]; then
  if [[ -d "$TMP_ROOT" ]]; then
    rm -f "$TMP_ROOT"/repomix-*.xml
    echo "[CLEAN] Removed temporary Repomix XML packs in $TMP_ROOT"
  fi
fi

if [[ "$CLEAN_WORKTREES" == "true" && -d "$WORKTREE_ROOT" ]]; then
  # Strict path guard: refuse to clean outside $HOME/.agy-web-bridge/
  case "$WORKTREE_ROOT" in
    "$HOME/.agy-web-bridge/"*) ;;
    *)
      echo "[ERR] Refusing to clean worktrees outside $HOME/.agy-web-bridge/: $WORKTREE_ROOT" >&2
      exit 1
      ;;
  esac

  for wt in "$WORKTREE_ROOT"/*; do
    [[ -d "$wt" && ! -L "$wt" ]] || continue
    echo "[CLEAN] Removing read-only worktree: $wt"
    # Attempt clean git worktree remove/prune via parent repo if .git pointer exists
    if [[ -f "$wt/.git" ]]; then
      gitdir="$(sed -n 's/^gitdir: //p' "$wt/.git" | head -n 1)"
      if [[ -n "$gitdir" ]]; then
        common_git="$(cd "$(dirname "$gitdir")/../.." 2>/dev/null && pwd || true)"
        if [[ -n "$common_git" && -d "$common_git" ]]; then
          git --git-dir="$common_git" worktree remove --force "$wt" 2>/dev/null || rm -rf "$wt"
          git --git-dir="$common_git" worktree prune 2>/dev/null || true
          continue
        fi
      fi
    fi
    rm -rf "$wt"
  done
fi

echo "[OK] agy-web-bridge cleanup complete."
