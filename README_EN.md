# agy-web-bridge

English | [简体中文](README.md)

A dual-engine bridge for **macOS + Antigravity (`agy`) + Gemini Web family-group accounts**: stay **exclusively inside `agy`** while automatically offloading heavy coding, test-fix loops, and auditing workloads to Gemini Web—and automatically balancing quota across multiple family-group web accounts with **zero popups and zero public exposure by default**.

> **License Boundary**: This repository is licensed under the [MIT License](LICENSE). Only when the optional `remote-mcp` engine is explicitly enabled for huge monorepos does it invoke a user-installed external `DicSeek/gemlatch` CLI binary (`GPL-3.0-only`) via `subprocess`. This repository does not include, import, vendor, or redistribute any `gemlatch` source code or binaries (see [NOTICE](NOTICE)).
> **Disclaimer**: Intended for personal local development, learning, and research. Before automating any web interface, review and comply with the target platform's Terms of Service, and never commit account credentials, cookies, or local runtime configs to Git.

## Pain Points Solved

- **Rapid `agy` quota burn**: Reading large repositories, writing multi-file implementations, iterating on failing unit tests, and running full-repo audits quickly exhaust Antigravity's high-tier model quota.
- **Broken flow from manual copy-paste**: Copying code back and forth to Gemini Web disrupts engineering focus, risks leaking secrets, and can clobber uncommitted local work.
- **Single-account rate limits**: Under heavy coding sessions, one Gemini Web account hits its 5-hour or weekly cap quickly—manually switching accounts and re-explaining context is tedious and error-prone.

## Key Advantages

- **Operate solely inside `agy`**: Give coding or audit instructions in `agy` as usual—never manually open browser tabs, copy-paste diffs, or juggle accounts. Context packing, web dispatch, patch application, local test execution, and rollback happen automatically in one closed loop.
- **Automatic workload offloading to Gemini Web (85%+ `agy` token savings)**: `agy` handles lightweight orchestration and final review while automatically offloading codebase reading, implementation, iterative test-fix loops, UI failure screenshot diagnosis, and pre-commit auditing to Gemini Web—running local test retries at 0 `agy` tokens.
- **Automatic multi-account web quota distribution (75% seamless rotation)**: Reads live 5-hour and weekly `/usage` via local CDP across your entire family-group account pool. Whenever an account hits 75% usage, rate-limits, or expires, it generates a compact `handoff.md` context summary and rotates seamlessly to the next healthy account—pooling multiple web quotas into one resilient backend.
- **Zero public exposure & fail-closed security**: The default `local-cdp` engine runs strictly over `127.0.0.1` loopback with `Repomix` + Secretlint fail-closed scanning (blocking uploads on suspected secrets), paired with `GitCheckpoint` (preserving staged/unstaged diffs) and 3-tier `git apply` rollback.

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

### 6. Enable Global Auto-Discovery in `agy` Across All Projects

Symlink this repository as a global Skill and add a short routing rule to `~/.gemini/GEMINI.md` so `agy` automatically discovers and invokes `agy-web-bridge` in any local repository:

```bash
# 1. Register as a global Skill
mkdir -p ~/.agents/skills
ln -sfn /path/to/agy-web-bridge ~/.agents/skills/agy-web-bridge

# 2. Append global routing rule to ~/.gemini/GEMINI.md (replace /path/to/agy-web-bridge with your local path)
cat <<'EOF' >> ~/.gemini/GEMINI.md

## Auto-Offload via agy-web-bridge
For multi-file reading, coding, unit-test loops, CUA failure screenshots, or pre-commit audits in any local Git repo, read and follow `/path/to/agy-web-bridge/SKILL.md` and offload via `web-bridge/web_dev_loop.py` instead of burning `agy` quota directly.
EOF
```

## Documentation (v2.1 Baseline)

- [Global Skill Specification (`SKILL.md`)](SKILL.md)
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
├── SKILL.md             # Global agy / Agent Skill definition
├── AGENTS.md            # agy delegation & exit-code specification
├── docs/                # Plan, PRD, and Technical Specification
├── web-bridge/          # Account pool manager, CDP usage checker, dual engines & test loop
│   ├── drivers/         # External local CDP driver adapters
│   ├── engines/         # local-cdp (default, zero public exposure) & remote-mcp (optional)
│   └── prompts/         # Standardized delegation, audit, and handoff prompt templates
└── tests/               # Unit tests & mock rotation state-machine tests
```
