---
name: agy-web-bridge
description: Offload heavy codebase reading, coding, unit-test iteration loops, CUA failure screenshot diagnosis, and pre-commit auditing from Antigravity (agy) to a local Gemini Web family-group account pool via web_dev_loop.py with automatic 75% quota rotation and zero public exposure.
---

# agy-web-bridge Skill

Use this skill whenever working on a local Git repository in Antigravity (`agy`) and the task involves multi-file codebase reading, feature implementation, refactoring, iterative unit-test fixing, UI/CUA failure screenshot diagnosis, or pre-commit / full-repo code auditing.

## 1. Pre-Flight Check (Auto-Wake Headless Family Pool)

Before dispatching a task, check whether the local family-group CDP pool is listening. If all accounts are offline, launch the headless pool first (uses isolated Chrome Beta if installed, zero popups, zero Dock conflict):

```bash
python3 <AGY_WEB_BRIDGE_DIR>/web-bridge/account_mgr.py list
# If offline, start the headless family pool:
bash <AGY_WEB_BRIDGE_DIR>/web-bridge/start_local_chrome.sh --headless
```

## 2. Standard Dispatch Commands (0 `agy` Tokens While Running)

### A. Feature Development / Bug Fix / Refactoring (`--mode dev`)

```bash
python3 <AGY_WEB_BRIDGE_DIR>/web-bridge/web_dev_loop.py \
  --repo <PROJECT_ROOT> \
  --mode dev \
  --engine auto \
  --task-file <TASK_MD> \
  --test-cmd "<pytest -q or npm test>"
```

### B. CUA / Playwright Failure Screenshot Diagnosis (`--mode fix-cua`)

When a Playwright or CUA test fails, never guess fixes blindly inside `agy`. Attach the failure screenshot and concise console/network error log:

```bash
python3 <AGY_WEB_BRIDGE_DIR>/web-bridge/web_dev_loop.py \
  --repo <PROJECT_ROOT> \
  --mode fix-cua \
  --engine auto \
  --task-file <CUA_FAILURE_MD> \
  --attach <FAILURE_SCREENSHOT_PNG> \
  --test-cmd "<pytest -q or npm test>"
```

### C. Pre-Commit Incremental Audit (`--mode audit --scope diff`)

Run before `git commit` (only commit on exit code `0`):

```bash
python3 <AGY_WEB_BRIDGE_DIR>/web-bridge/web_dev_loop.py \
  --repo <PROJECT_ROOT> \
  --mode audit \
  --scope diff \
  --engine auto
```

## 3. Deterministic Exit-Code Protocol

| Exit Code | Meaning | Required Action |
| :--- | :--- | :--- |
| `0` | Success (`TESTS_PASSED` / `AUDIT_CLEAN`) | Proceed to next step (CUA verification or `git commit`). |
| `1` | Fatal / `SECRETLINT_BLOCKED` / `auth_expired` | Stop immediately. Do not auto-retry. If `SECRETLINT_BLOCKED`, ask the user to sanitize secrets or update `.gitignore`. If `auth_expired`, prompt user to re-login with `start_local_chrome.sh --visible --account <id>`. |
| `2` | `MAX_ROUNDS_EXHAUSTED` (`ESCALATE_TO_AGY_XHIGH`) | Escalate to `agy --effort xhigh` (or fallback model) to decide the fix, then optionally hand implementation back to Web. |
| `3` | `POOL_EXHAUSTED` (all family accounts >= 75% or cooling down) | Pause and show live account percentages/reset times from `account_mgr.py list`; ask user whether to wait or continue in `agy`. |
| `4` | `AUDIT_P0_BLOCKED` | Block `git commit`; send the P0 findings back via `--mode dev` and re-audit. |
| `5` | `CONTEXT_TOO_LARGE` (> 500K tokens in coding mode) | Never open a public tunnel silently. Narrow scope with `--include "<subdir/**>"` first, or ask user to start `start_remote_tunnel.sh`. |
| `6` | `NEEDS_HUMAN` (login / CAPTCHA / confirmation card) | Pause and ask the user to complete manual verification in the isolated Chrome window. |

## 4. Safety Invariants

- Never read or print `~/.agy-web-bridge/profiles/`, `accounts.local.json`, or `accounts_state.json` secrets into chat.
- Never bypass Secretlint (`SECRETLINT_BLOCKED`) or force-commit over `AUDIT_P0_BLOCKED`.
- Keep all local dev servers bound strictly to `127.0.0.1`.
