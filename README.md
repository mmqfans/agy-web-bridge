# agy-web-bridge

[English](README_EN.md) | 简体中文

面向 **macOS + Antigravity (`agy`) + Gemini Web 家庭号池** 的双引擎联合开发桥接器：让你**只需留在 `agy` 内操作**，自动将高 Token 消耗的开发、测试修复与代码审计载荷卸载到 Gemini Web，并在多个家庭组 Web 账号之间自动检测额度、无感轮换，全程 **0 弹窗、默认零公网暴露**。

> **开源协议边界**：本仓库采用 [MIT License](LICENSE)。仅在可选超大仓 `remote-mcp` 模式下通过独立子进程（`subprocess`）调用用户自行安装的 `DicSeek/gemlatch`（`GPL-3.0-only`），本仓库不包含、不导入也不分发其任何源码或二进制（详见 [NOTICE](NOTICE)）。
> **使用声明**：本项目仅供个人本地开发、学习与研究使用。自动化操作网页端前，请使用者自行评估并遵守目标平台的服务条款（Terms of Service），切勿在仓库内提交任何账号凭据、Cookie 或本地配置文件。

## 要解决的核心痛点

- **`agy` 额度消耗过快**：大型代码库通读、功能实现、反复跑单测改 Bug、全仓审计都会极快烧光 `agy` 的高阶模型额度。
- **手动切 Web 端割裂心流**：手工复制代码给 Gemini Web、再粘贴回本地不仅低效，还容易误传敏感密钥或覆盖未提交代码。
- **单 Web 账号容易撞限额**：高强度开发时，单个 Gemini Web 账号的 5 小时或周额度很快见底，人工换号、重新交代上下文既繁琐又容易丢失进度。

## 核心优势

- **仅在 `agy` 内一站式操作**：你只需要在 `agy` 中像平时一样下达开发或审计任务，无需手动切换浏览器、复制粘贴代码或人工管号；打包、分发、应用补丁、跑本机单测与失败回滚全部自动闭环。
- **自动分配工作载荷到 Web 端（省 ≥ 85% `agy` 额度）**：`agy` 只负责轻量编排与最终把关，将读代码、写实现、单测迭代修复循环、UI 报错截图诊断、提交前代码审计等重 Token 环节自动卸载到 Gemini Web，本机单测循环全程 0 `agy` Token。
- **自动调度多个 Web 家庭号额度（75% 无感轮换）**：通过本地 CDP 直读各家庭号实时 5 小时与周 `/usage`，任意账号达到 75% 阈值、触发限流或登录态失效时，自动生成结构化 `handoff.md` 交接上下文并无缝切至下一个可用账号，把整个家庭组的 Web 额度合并成单一高可用算力池。
- **默认零公网暴露 + 密钥硬拦截**：默认 `local-cdp` 引擎全程仅走 `127.0.0.1` 回环，内置 `Repomix` + Secretlint 扫描（检出疑似密钥立即阻断上传），配合 `GitCheckpoint`（保护暂存/未暂存改动）与三级 `git apply` 失败回滚，安全可控。

## 快速上手（家庭号独立窗口配置）

**核心前提**：本工具通过本地回环 CDP（`127.0.0.1`）调度多个 Gemini Web 家庭组账号，每个账号必须运行在**各自独立的 Chrome Profile 与独立端口**中（目录位于仓库外的 `~/.agy-web-bridge/profiles/<id>`，权限 `0700`，绝不保存密码或 Cookie 到 JSON）。

### 1. 推荐：安装独立的 Google Chrome Beta（避免与日常 Chrome 冲突）

在 macOS 上，如果家庭号池与日常浏览共用同一个 `Google Chrome.app`，当日常 Chrome 关闭而后台家庭号窗口仍在运行时，点击程序坞图标会受系统单实例机制影响无法拉起日常窗口。推荐安装独立的 `Google Chrome Beta` 专供家庭号池使用（`start_local_chrome.sh` 会自动优先检测并使用它）：

```bash
brew install --cask google-chrome@beta
```

### 2. 登记家庭组账号（按需登记多个，例如 3 个）

```bash
python3 web-bridge/account_mgr.py add family-1
python3 web-bridge/account_mgr.py add family-2
python3 web-bridge/account_mgr.py add family-3
```

### 3. 打开各家庭号独立窗口并完成首次手动登录

首次使用或登录态过期时，请用 `--visible` 前台拉起对应账号的独立窗口，在各自窗口中分别登录对应的家庭组 Google 账号（**切勿在同一个窗口内切换多个账号**，务必确保每个独立窗口仅登录对应的一个家庭号）：

```bash
# 逐个前台打开独立窗口完成登录（也可省略 --account 一次打开全部）
bash web-bridge/start_local_chrome.sh --visible --account family-1
bash web-bridge/start_local_chrome.sh --visible --account family-2
bash web-bridge/start_local_chrome.sh --visible --account family-3
```

登录完成后，验证所有家庭号均已就绪：

```bash
python3 web-bridge/account_mgr.py check
python3 web-bridge/account_mgr.py list
```

### 4. 日常无干扰运行与按需启停

完成首次登录后，日常无需在桌面保留多个浏览器窗口，可以直接切换到**无头后台模式**（无窗口、无程序坞图标），不跑任务时可随时关闭（登录态已持久化在 `~/.agy-web-bridge/profiles/` 中）：

```bash
# 停止已打开的前台窗口（仅关闭家庭号池端口进程，不影响日常 Chrome）
bash web-bridge/start_local_chrome.sh --stop

# 无头后台启动所有已登记的家庭号实例（推荐日常使用）
bash web-bridge/start_local_chrome.sh --headless
```

### 5. 本地驱动与任务执行

- **前置依赖**：Python 3.11+、Node.js 20+（`npx repomix` 内置 Secretlint 安全扫描，无需额外配置）。
- **安装外置本地 CDP 驱动**（`@ferrianes/gemini-mcp`，默认放到 `~/.agy-web-bridge/refs/gemini-mcp`，或通过环境变量 `GEMINI_MCP_DIST` 指定 `dist/gemini.js` 路径）：

```bash
mkdir -p ~/.agy-web-bridge/refs
git clone https://github.com/ferrianes/gemini-mcp.git ~/.agy-web-bridge/refs/gemini-mcp
cd ~/.agy-web-bridge/refs/gemini-mcp && npm install && npm run build
```

就绪后即可在目标 Git 仓库中发起 0-Token 委派循环：

```bash
python3 web-bridge/web_dev_loop.py \
  --repo /path/to/your-project \
  --mode dev \
  --task "实现指定功能并补充单元测试" \
  --test-cmd "pytest -q"
```

### 6. 让 `agy` 在任意项目自动识别（全局挂载）

将本仓库软链为全局 Skill，并在 `~/.gemini/GEMINI.md` 中添加全局调度规则，之后你在任意本地项目里使用 `agy` 都会自动识别并调用本桥接器：

```bash
# 1. 注册全局 Skill
mkdir -p ~/.agents/skills
ln -sfn /path/to/agy-web-bridge ~/.agents/skills/agy-web-bridge

# 2. 追加全局规则到 ~/.gemini/GEMINI.md（将 /path/to/agy-web-bridge 替换为本机实际路径）
cat <<'EOF' >> ~/.gemini/GEMINI.md

## Auto-Offload via agy-web-bridge
For multi-file reading, coding, unit-test loops, CUA failure screenshots, or pre-commit audits in any local Git repo, read and follow `/path/to/agy-web-bridge/SKILL.md` and offload via `web-bridge/web_dev_loop.py` instead of burning `agy` quota directly.
EOF
```

## 核心文档（v2.1 基线）

- [全局 Skill 接入说明（SKILL.md）](SKILL.md)
- [总体架构、操作手册与实施计划](docs/WEB_DELEGATE_PLAN.md)
- [产品需求文档（PRD）](docs/WEB_DELEGATE_PRD.md)
- [技术规格说明书（SPEC）](docs/WEB_DELEGATE_SPEC.md)

## 目录结构

```text
agy-web-bridge/
├── LICENSE              # MIT 开源协议
├── NOTICE               # 第三方可选外部 CLI 协议边界声明
├── README.md            # 中文说明文档
├── README_EN.md         # 英文说明文档
├── SKILL.md             # agy / Agent 全局 Skill 定义
├── AGENTS.md            # agy 联合开发委派与退出码规范
├── docs/                # 架构计划、操作手册、PRD 与 SPEC
├── web-bridge/          # 家庭号管理、CDP 查额、双引擎与 0-Token 闭环脚本
│   ├── drivers/         # 外置本地 CDP 驱动适配层
│   ├── engines/         # local-cdp（默认零公网）与 remote-mcp（可选超大仓）
│   └── prompts/         # 标准化委派、审计与交接 Prompt 模板
└── tests/               # 单元测试与 Mock 切号状态机测试
```
