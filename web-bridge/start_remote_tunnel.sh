#!/usr/bin/env bash
# Optional Engine B (Huge Monorepos Only): Start read-only git worktree + external gemlatch + Cloudflare Tunnel.
# Security invariants:
# - Exposes ONLY a clean git worktree (zero .env*, zero untracked files)
# - Uses empty allowlist.toml (no shell exec, no file mutations)
# - Binds gemlatch strictly to 127.0.0.1:3006

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${1:?Usage: $0 <repo_dir> [cloudflared_tunnel_name]}"
TUNNEL_NAME="${2:-${AGY_WEB_CF_TUNNEL:-}}"
GATEWAY_PORT="${AGY_WEB_GATEWAY_PORT:-3006}"
WORKTREE_ROOT="${AGY_WEB_WORKTREE_ROOT:-$HOME/.agy-web-bridge/worktrees}"
PID_DIR="$HOME/.agy-web-bridge/pids"

mkdir -p "$WORKTREE_ROOT" "$PID_DIR"
chmod 700 "$WORKTREE_ROOT" "$PID_DIR"

if ! command -v gemlatch >/dev/null 2>&1; then
  echo "[ERR] External binary 'gemlatch' (>= v0.5.2) not found in PATH." >&2
  exit 1
fi

REPO_ABS="$(cd "$REPO_DIR" && pwd)"
REPO_NAME="$(basename "$REPO_ABS")"
WT_DIR="$WORKTREE_ROOT/$REPO_NAME"

if [[ ! -d "$WT_DIR" ]]; then
  echo "[WORKTREE] Creating clean read-only worktree at $WT_DIR"
  git -C "$REPO_ABS" worktree add --detach "$WT_DIR" HEAD
fi

echo "[GEMLATCH] Starting read-only MCP server on 127.0.0.1:$GATEWAY_PORT (worktree: $WT_DIR)"
gemlatch serve \
  --host 127.0.0.1 \
  --port "$GATEWAY_PORT" \
  --root "$WT_DIR" \
  --allowlist "$SCRIPT_DIR/allowlist.toml" \
  >"$PID_DIR/gemlatch.log" 2>&1 &
echo $! >"$PID_DIR/gemlatch.pid"

if [[ -n "$TUNNEL_NAME" ]]; then
  if ! command -v cloudflared >/dev/null 2>&1; then
    echo "[ERR] cloudflared not found in PATH." >&2
    exit 1
  fi
  echo "[TUNNEL] Starting Cloudflare Named Tunnel: $TUNNEL_NAME"
  cloudflared tunnel run "$TUNNEL_NAME" >"$PID_DIR/cloudflared.log" 2>&1 &
  echo $! >"$PID_DIR/cloudflared.pid"
else
  echo "[INFO] No tunnel name provided; gemlatch is running locally on 127.0.0.1:$GATEWAY_PORT only."
fi
