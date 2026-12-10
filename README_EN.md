# agy-web-bridge

English | [简体中文](README.md)

A dual-engine bridge for **macOS + Antigravity (`agy`) + Gemini Web family-group accounts**: defaults to **zero public exposure `local-cdp`** (`Repomix` + Secretlint + local loopback Chrome CDP), with an optional **strictly read-only `remote-mcp`** engine for very large monorepos. Combined with **direct CDP `/usage` 75% auto-rotation** and a **local 0-Token test loop**, it offloads **85%+ of high-token tasks** (codebase reading, coding, unit-test iteration, CUA screenshot diagnosis, and auditing) to a family-group pool of Gemini Web accounts with **zero popups**.

> **License Boundary**: This repository is licensed under the [MIT License](LICENSE). Only when the optional `remote-mcp` engine is explicitly enabled for huge monorepos does it invoke a user-installed external `DicSeek/gemlatch` CLI binary (`GPL-3.0-only`) via `subprocess`. This repository does not include, import, vendor, or redistribute any `gemlatch` source code or binaries (see [NOTICE](NOTICE)).
> **Disclaimer**: Intended for personal local development, learning, and research. Before automating any web interface, review and comply with the target platform's Terms of Service, and never commit account credentials, cookies, or local runtime configs to Git.

## Quick Start (Isolated Family-Account Chrome Windows)

**Core Requirement**: `agy-web-bridge` drives multiple Gemini Web family-group accounts over local loopback CDP (`127.0.0.1`). Each account must run in its **own isolated Chrome profile and dedicated port** (stored outside the Git repository at `~/.agy-web-bridge/profiles/<id>` with `0700` permissions; passwords and cookies are never stored in JSON).

### 1. Recommended: Install Google Chrome Beta (Avoid Daily Chrome Conflicts)

On macOS, if the family pool shares `/Applications/Google Chrome.app` with your everyday browser, macOS's single-instance activation will redirect Dock clicks to the background pool instance whenever your daily Chrome is closed. Installing **Google Chrome Beta** (`com.google.Chrome.beta`) gives the pool a separate Bundle ID so both browsers stay 100% isolated (`start_local_chrome.sh` automatically detects and prefers Chrome Beta when installed):

```bash
brew install --cask google-chrome@beta
```

### 2. Register Family-Group Accounts (e.g., 3 Accounts)

```bash
python3 web-bridge/account_mgr.py add family-1
python3 web-bridge/account_mgr.py add family-2
python3 web-bridge/account_mgr.py add family-3
```

### 3. Open an Isolated Window for Each Account and Sign In Once

On first setup (or if a session expires), launch each account in foreground `--visible` mode and sign in manually to its corresponding family-group Google account (**never switch multiple accounts inside the same window**—keep a strict 1-to-1 mapping between each isolated window and its family account):

```bash
# Open each isolated window in the foreground to sign in (or omit --account to open all)
bash web-bridge/start_local_chrome.sh --visible --account family-1
bash web-bridge/start_local_chrome.sh --visible --account family-2
bash web-bridge/start_local_chrome.sh --visible --account family-3
```

Verify that all accounts are `active` and readable:

```bash
python3 web-bridge/account_mgr.py check
python3 web-bridge/account_mgr.py list
```

### 4. Distraction-Free Background Operation

Once signed in, you do not need to keep multiple browser windows open on your desktop. Switch to **headless background mode** (zero windows, zero Dock icons), and stop the pool anytime when idle (sessions remain persisted under `~/.agy-web-bridge/profiles/`):

```bash
# Stop the foreground windows (targets only family-pool ports, never touches daily Chrome)
bash web-bridge/start_local_chrome.sh --stop

# Launch all registered family accounts in headless background mode (recommended for daily use)
bash web-bridge/start_local_chrome.sh --headless
```

### 5. Local CDP Driver & Running a Task

- **Prerequisites**: Python 3.11+, Node.js 20+ (`npx repomix` includes built-in Secretlint security checks).
- **Install the external local CDP driver** (`@ferrianes/gemini-mcp`) under `~/.agy-web-bridge/refs/gemini-mcp` (or point `GEMINI_MCP_DIST` to its built `dist/gemini.js`):

```bash
mkdir -p ~/.agy-web-bridge/refs
git clone https://github.com/ferrianes/gemini-mcp.git ~/.agy-web-bridge/refs/gemini-mcp
cd ~/.agy-web-bridge/refs/gemini-mcp && npm install && npm run build
```

Run a 0-Token development loop against any local Git repository:

```bash
python3 web-bridge/web_dev_loop.py \
  --repo /path/to/your-project \
  --mode dev \
  --task "Implement the requested feature and add unit tests" \
  --test-cmd "pytest -q"
```

## Documentation (v2.1 Baseline)

- [Architecture, Operations Manual & Implementation Plan (ZH)](docs/WEB_DELEGATE_PLAN.md)
- [Product Requirements Document (ZH)](docs/WEB_DELEGATE_PRD.md)
- [Technical Specification (ZH)](docs/WEB_DELEGATE_SPEC.md)

## Repository Layout

```text
agy-web-bridge/
├── LICENSE              # MIT License
├── NOTICE               # Third-party optional external CLI boundary notice
├── README.md            # Chinese README
├── README_EN.md         # English README
├── docs/                # Plan, PRD, and Technical Specification
├── web-bridge/          # Account pool manager, CDP usage checker, dual engines & test loop
│   ├── drivers/         # External local CDP driver adapters
│   ├── engines/         # local-cdp (default, zero public exposure) & remote-mcp (optional)
│   └── prompts/         # Standardized delegation, audit, and handoff prompt templates
└── tests/               # Unit tests & mock rotation state-machine tests
```
