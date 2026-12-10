#!/usr/bin/env bash
# Launch (or stop) isolated local loopback Chrome instances for enabled family accounts.
# Security invariants:
# - Strictly binds to 127.0.0.1 (never 0.0.0.0)
# - NEVER passes --remote-allow-origins=*
# - Profile directories live outside Git repo with chmod 700
#
# Usage:
#   start_local_chrome.sh                       # Default: hidden background launch (macOS open -g -j -n)
#   start_local_chrome.sh --headless            # Headless launch (--headless=new, zero window / zero Dock icon)
#   start_local_chrome.sh --visible             # Foreground visible launch (for first-time login / re-auth)
#   start_local_chrome.sh --visible --account family-4
#   start_local_chrome.sh --daily               # Launch a fresh daily Chrome window (default profile)
#   start_local_chrome.sh --stop                # Gracefully stop only family-pool Chrome instances
#   start_local_chrome.sh [path/to/accounts.local.json]

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG_FILE="$SCRIPT_DIR/accounts.local.json"
if [[ -n "${AGY_WEB_CHROME_BIN:-}" ]]; then
  CHROME_BIN="$AGY_WEB_CHROME_BIN"
elif [[ -x "/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta" ]]; then
  CHROME_BIN="/Applications/Google Chrome Beta.app/Contents/MacOS/Google Chrome Beta"
else
  CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
fi
LOG_DIR="${AGY_WEB_LOG_DIR:-$HOME/.agy-web-bridge/logs}"
MODE="hidden"
ACTION="start"
TARGET_ACCOUNT=""

usage() {
  cat <<'EOF'
Usage: start_local_chrome.sh [options] [config_file]

Options:
  --hidden, --bg       Launch hidden in background without stealing focus (default)
  --headless           Launch in Chrome --headless=new mode (no window, no Dock icon)
  --visible, --login   Launch visible in foreground (for Google login / re-auth)
  --daily              Launch a fresh daily Chrome window (default profile, bypasses macOS single-instance activation)
  --account <id>       Only act on a single account ID (e.g. family-1)
  --stop               Gracefully stop running family-pool Chrome instances
  --config <path>      Path to accounts.local.json
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --hidden|--bg|--minimize)
      MODE="hidden"
      shift
      ;;
    --headless)
      MODE="headless"
      shift
      ;;
    --visible|--login)
      MODE="visible"
      shift
      ;;
    --daily)
      ACTION="daily"
      shift
      ;;
    --stop)
      ACTION="stop"
      shift
      ;;
    --account)
      if [[ $# -lt 2 ]]; then
        echo "[ERR] --account requires an account ID" >&2
        exit 1
      fi
      TARGET_ACCOUNT="$2"
      shift 2
      ;;
    --config)
      if [[ $# -lt 2 ]]; then
        echo "[ERR] --config requires a file path" >&2
        exit 1
      fi
      CONFIG_FILE="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "[ERR] Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
    *)
      CONFIG_FILE="$1"
      shift
      ;;
  esac
done

# Detect macOS .app bundle path for native launch.
CHROME_APP=""
if [[ "$(uname -s)" == "Darwin" && "$CHROME_BIN" == *".app/Contents/MacOS/"* ]]; then
  CHROME_APP="${CHROME_BIN%%/Contents/MacOS/*}"
fi

if [[ "$ACTION" == "daily" ]]; then
  DAILY_APP="/Applications/Google Chrome.app"
  if [[ -d "$DAILY_APP" ]]; then
    echo "[START:daily] Opening a new daily Google Chrome instance..."
    open -n -a "$DAILY_APP"
  elif [[ -n "$CHROME_APP" ]]; then
    echo "[START:daily] Opening a new daily Chrome instance..."
    open -n -a "$CHROME_APP"
  else
    nohup "$CHROME_BIN" >/dev/null 2>&1 < /dev/null &
  fi
  exit 0
fi

if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "[ERR] Config not found: $CONFIG_FILE" >&2
  echo "      Run: python3 $SCRIPT_DIR/account_mgr.py add family-1" >&2
  exit 1
fi

if [[ "$ACTION" == "start" && ! -x "$CHROME_BIN" ]]; then
  echo "[ERR] Chrome binary not found at: $CHROME_BIN" >&2
  echo "      Set AGY_WEB_CHROME_BIN to override." >&2
  exit 1
fi

mkdir -p "$LOG_DIR"
chmod 700 "$LOG_DIR"

# Avoid subshell pipe so backgrounded processes are not tied to a pipe subshell.
ENTRIES="$(python3 - "$CONFIG_FILE" "$TARGET_ACCOUNT" <<'PY'
import json, os, sys
cfg = json.load(open(sys.argv[1], encoding="utf-8"))
target = sys.argv[2]
for a in sorted(cfg.get("accounts", []), key=lambda x: x.get("priority", 999)):
    if not a.get("enabled", True):
        continue
    if target and a["id"] != target:
        continue
    p = os.path.expanduser(a["user_data_dir"])
    print(f"{a['id']}\t{a['cdp_port']}\t{p}")
PY
)"

while IFS=$'\t' read -r acct_id port profile_dir; do
  [[ -z "$acct_id" ]] && continue

  if [[ "$ACTION" == "stop" ]]; then
    pids="$(lsof -tiTCP:"$port" -sTCP:LISTEN -n -P 2>/dev/null || true)"
    if [[ -z "$pids" ]]; then
      echo "[SKIP] $acct_id not running on 127.0.0.1:$port"
      continue
    fi
    echo "[STOP] $acct_id (127.0.0.1:$port, pid: $(echo "$pids" | tr '\n' ' '))"
    # shellcheck disable=SC2086
    kill $pids 2>/dev/null || true
    continue
  fi

  mkdir -p "$profile_dir"
  chmod 700 "$profile_dir"
  if lsof -iTCP:"$port" -sTCP:LISTEN -n -P >/dev/null 2>&1; then
    echo "[SKIP] $acct_id already listening on 127.0.0.1:$port"
    continue
  fi

  log_file="$LOG_DIR/${acct_id}.log"
  CHROME_ARGS=(
    --remote-debugging-address=127.0.0.1
    --remote-debugging-port="$port"
    --user-data-dir="$profile_dir"
    --no-first-run
    --no-default-browser-check
    --disable-background-timer-throttling
    --disable-backgrounding-occluded-windows
    --disable-renderer-backgrounding
    "https://gemini.google.com"
  )

  if [[ "$MODE" == "headless" ]]; then
    echo "[START:headless] $acct_id -> 127.0.0.1:$port (log: $log_file)"
    nohup "$CHROME_BIN" --headless=new "${CHROME_ARGS[@]}" >"$log_file" 2>&1 < /dev/null &
    disown || true
  elif [[ "$MODE" == "hidden" && -n "$CHROME_APP" ]]; then
    echo "[START:hidden] $acct_id -> 127.0.0.1:$port (profile: $profile_dir)"
    open -g -j -n -a "$CHROME_APP" --args "${CHROME_ARGS[@]}"
  elif [[ "$MODE" == "hidden" ]]; then
    echo "[START:minimized] $acct_id -> 127.0.0.1:$port (log: $log_file)"
    nohup "$CHROME_BIN" --start-minimized "${CHROME_ARGS[@]}" >"$log_file" 2>&1 < /dev/null &
    disown || true
  else
    echo "[START:visible] $acct_id -> 127.0.0.1:$port (log: $log_file)"
    nohup "$CHROME_BIN" "${CHROME_ARGS[@]}" >"$log_file" 2>&1 < /dev/null &
    disown || true
  fi

  # Brief readiness check (up to 3s) so immediate startup failures surface clearly.
  ready=0
  for _ in 1 2 3 4 5 6; do
    if lsof -iTCP:"$port" -sTCP:LISTEN -n -P >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 0.5
  done
  if [[ "$ready" -eq 1 ]]; then
    echo "  [OK] $acct_id listening on 127.0.0.1:$port"
  else
    echo "  [WARN] $acct_id not yet listening on 127.0.0.1:$port (check $log_file)"
    if [[ -s "$log_file" ]]; then
      tail -n 5 "$log_file" | sed 's/^/    /'
    fi
  fi
done <<< "$ENTRIES"

if [[ "$ACTION" == "stop" ]]; then
  echo "[OK] Requested shutdown for local loopback Chrome instances."
else
  echo "[OK] Local loopback Chrome instances initialized."
fi
