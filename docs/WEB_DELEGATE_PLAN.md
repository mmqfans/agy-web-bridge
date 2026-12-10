# Antigravity 主控 + Gemini Web 家庭号池联合开发架构与实施计划（v2.1）

> 本文档为 `agy-web-bridge` 的总体架构、操作手册与实施路线图，与 `docs/WEB_DELEGATE_PRD.md`、`docs/WEB_DELEGATE_SPEC.md` 同属 **v2.1 双引擎基线**：以 **Antigravity (`agy`) 为唯一发起入口**，默认走 **彻底零公网的 `local-cdp`（本地 `Repomix` + Secretlint + Chrome CDP）**，仅在超大单仓时可选切换为 **纯只读 `remote-mcp`（外部 `gemlatch` + Cloudflare WAF / 自建 VPS）**，配合 **家庭号池 CDP 直读 `/usage` 75% 精准轮换** 与 **本机 0-Token 单测闭环**，将 **85% 以上高 Token 消耗**卸载至 Gemini Web（Gemini 4 Neon 默认 `high`），全程 **0 弹窗**。

---

## 1. 核心目标与四条设计红线

1. **唯一发起入口**：开发者只在 Antigravity (`agy`) 中提需求，所有委派、单测修复循环、家庭号切换与代码审计均由底层脚本自动流转。
2. **默认彻底零公网（Zero Public Endpoint）**：默认 `--engine auto` 优先走 `local-cdp`，**0 公网端口、0 域名、0 隧道、0 Developer Mode 门槛**；超限时绝不静默打开公网端口。
3. **全程零弹窗 + 单测内循环 0 `agy` Token**：Web 端只输出标准 `unified diff` 或审计报告，绝不远程改文件或执行命令；由本机 `web_dev_loop.py` 驱动 `git apply` + `pytest`/`npm test` + 报错自动回传循环，单测全绿前不唤醒 `agy` 大模型。
4. **安全与协议强隔离**：
   - 本地 Chrome CDP 强制绑定 `127.0.0.1`、禁止 `--remote-allow-origins=*`，Profile 置于仓库外非云同步目录（`~/.agy-web-bridge/profiles/<id>`，`chmod 700`）。
   - `Repomix` 强制开启 Secretlint **Fail-Closed 阻断**（检出敏感信息直接 `exit 1`，绝不上传）。
   - **GPL-3.0-only 隔离红线**：`DicSeek/gemlatch` 采用 `GPL-3.0-only` 协议，本 MIT 仓库仅在可选 `remote-mcp` 模式下通过独立 `subprocess` 调用用户自行安装的 `gemlatch` CLI，严禁 vendoring 源码、导入内部模块或随本仓打包分发其二进制。

---

## 2. 整体双引擎闭环架构

```text
开发者在 Antigravity (agy) 提需求（唯一入口）
   │  命中 AGENTS.md 委派规则，执行 1 条脚本命令（等待期间 agy 0 Token）
   ▼
web_dev_loop.py（0-Token 闭环控制器 + 家庭号池 75% 调度器）
   │  1) cdp_usage.py 直读活跃家庭号 https://gemini.google.com/usage
   │     若 Current usage (5h) >= 75% 或 Weekly limit >= 75%：
   │     自动生成 handoff.md（<=2KiB），切换至下一个健康家庭号 CDP 端口
   │  2) 引擎路由（--engine auto，默认）：
   │     ├─ [默认·零公网] local-cdp：Repomix + Secretlint 打包（<=500K Tokens）
   │     │   ──▶ 本机 Chrome CDP 直接上传给 Gemini Web（0 公网端口）
   │     └─ [可选·超大仓] remote-mcp：仅在显式开启时调纯只读 gemlatch + WAF 隧道
   ▼
Gemini Web（Neon 默认 high）返回带 Sentinel 校验标记的 unified diff / 审计报告
   ▼
web_dev_loop.py 本地落盘与验证（0 agy Token）
   │  Git 检查点 ──▶ git apply 容错阶梯（--recount/--ignore-whitespace/--3way）
   │  ──▶ 独立进程组跑本机 pytest / npm test（带超时与 killpg 清理）
   │  └─ 失败：头尾截断报错栈自动回传 Web 端（最多 3 轮；超限 exit 2 触发升格）
   ▼
Antigravity (agy) 本机收尾、CUA 验收与升格仲裁
   │  1) 拉起本地 dev server 跑 npx playwright test --screenshot=only-on-failure
   │  2) CUA 失败：调 web_dev_loop.py --mode fix-cua --attach <截图> 回传 Web 看图修补
   │  3) 仅连续卡壳返回 exit 2 时：agy 升格 --effort xhigh（或 Claude 池）拍板
   │  4) git commit 前自动跑 web_dev_loop.py --mode audit --scope diff，无 P0 即提交
```

---

## 3. 任务分工与配额路由矩阵

| 任务阶段 | 执行方 | 消耗额度池 | 引擎与弹窗状态 |
| :--- | :--- | :--- | :--- |
| **需求拆解、全仓读码、常规架构决策（90%）** | Gemini Web（Neon 默认 `high`） | 家庭号 Web 池 | 默认 `local-cdp`（0 公网、0 弹窗） |
| **功能实现、Bug 修复、Playwright 脚本编写** | Gemini Web 产出 `unified diff` | 家庭号 Web 池 | 默认 `local-cdp`（0 公网、0 弹窗） |
| **`git apply` + `pytest` / `npm test` 迭代修复** | `web_dev_loop.py` 本地脚本 + Web 端 | 家庭号 Web 池（**`agy` 0 消耗**） | 0 弹窗，复用本机依赖 |
| **拉起本地服务 + Playwright CUA 测试 + 失败截屏** | Antigravity (`agy`) 本机执行 | 极低 `agy` 额度 | 原生执行，无沙箱端口限制 |
| **CUA 失败视觉诊断（看图修 UI/交互）** | Gemini Web（多附件上传 PNG + 增量 diff） | 家庭号 Web 池 | 0 弹窗，吃 Web 多模态额度 |
| **提交前增量 Diff 审计 / 定期全仓体检** | Gemini Web（`--mode audit`，全仓允许 `--compress`） | 家庭号 Web 池 | 0 弹窗，输出 P0/P1/P2 报告 |
| **极难硬骨头攻坚仲裁（`exit 2` 升格）** | Antigravity（`--effort xhigh` 或 Claude 池） | 少量 `agy` 额度 | 拍板后仍交回 Web 落地 |

---

## 4. 家庭号池、75% 精准轮换与操作手册

### 4.1 家庭号物理隔离与 75% 精准判定
- **一账号一目录一端口**：每个家庭号绑定独立目录 `~/.agy-web-bridge/profiles/<id>`（仓库外、排除 iCloud/Dropbox 同步、`chmod 700`）和独立回环端口（`127.0.0.1:9222/9223/9224...`），绝不存密码或 Cookie。
- **CDP 直读 `/usage`（0 Token、无估算误差）**：`cdp_usage.py` 复用对应端口读取 `https://gemini.google.com/usage` 的 `Current usage`（5h）与 `Weekly limit`（周）真实百分比，状态文件 `accounts_state.json` 采用 `fcntl.flock` 文件锁 + 原子 `os.replace` 写入。
- **双阈值 + 限流即时失效**：任一指标 `>= 75%` 或触发限流时，立即作废缓存、标记冷却并自动生成结构化 `handoff.md`（≤ 2 KiB，含任务目标、已改文件清单、最近报错摘要、**已排除的无效尝试**），切至下一个健康家庭号以 `--new-chat` 无感续跑。

### 4.2 家庭号首次登记操作手册（默认零公网版，每个号只做一次）
原理是把每个家庭号分别关进**自己独立的 Chrome 窗口**（1 号在 `9222` 端口，2 号在 `9223` 端口……互不串号）。默认零公网模式下**不需要开隧道、也不需要配 Developer Mode**，每登记一个家庭号只需 3 步：

1. **在终端敲一行命令，弹出专属 Chrome**：
   运行 `python3 web-bridge/account_mgr.py add family-1`。脚本会自动分配空闲端口（从 `9222` 递增）、在仓库外创建 `0700` 隔离目录并写入 `accounts.local.json`，随后**自动弹出一个全新的空白 Chrome 窗口**，打开 `gemini.google.com` 与 `gemini.google.com/usage`。
2. **在弹出的 Chrome 里登录家庭号**：
   像平时上网一样登录你的 **1 号家庭 Google 账号**，并切到旁边 `gemini.google.com/usage` 标签页，确认页面上能正常显示用量百分比。
3. **回到终端按一下回车完成入池**：
   切回终端按回车，脚本自动通过 `127.0.0.1:9222` 检查登录态并读取 `/usage` 百分比。看到 `family-1 登记成功` 即完成，登录态永久记住。

> **添加 2 号、3 号家庭号**：重复上述 3 步，敲 `python3 web-bridge/account_mgr.py add family-2`（自动分配 `9223` 端口）即可。
> **若需开启超大仓 `remote-mcp` 引擎（可选）**：先启动 `start_remote_tunnel.sh` 复制共用 MCP URL，登记时加上 `--with-mcp` 参数（`account_mgr.py add family-1 --with-mcp`），脚本会额外打开 `gemini.google.com/devmode` 引导粘贴 MCP 地址。

- **日常运维命令**：
  - `python3 web-bridge/account_mgr.py list`：查看全池家庭号、端口、实时 5h/周百分比及状态。
  - `python3 web-bridge/account_mgr.py check`：巡检掉登录（`auth_expired`）或 CDP 异常的账号。
  - `python3 web-bridge/account_mgr.py enable|disable|remove <id>`：随时上下线家庭号。

---

## 5. 四阶段实施路线图（对齐 v2.1 双引擎架构）

### Phase 1：零公网底座与默认引擎 `local-cdp`（预计 1 小时）
- [ ] 创建 `web-bridge/accounts.example.json`（含 `local_cdp` 与默认关闭的 `remote_mcp` 配置段）及 `web-bridge/prompts/` 模板。
- [ ] 实现 `web-bridge/account_mgr.py`（默认零公网 3 步入池 + 可选 `--with-mcp`、`list`/`check`/`enable`/`disable`/`remove`）与 `web-bridge/start_local_chrome.sh` / `stop_web_bridge.sh`（强绑 `127.0.0.1`、禁止 `--remote-allow-origins=*`、`chmod 700` Profile）。
- [ ] 实现 `web-bridge/engines/base.py` 与默认零公网引擎 `web-bridge/engines/local_cdp.py`（`Repomix` + Secretlint Fail-Closed 拦截 + 500K 阈值判定 + 临时 XML 仓库外 `0700` 目录自动清理 + CDP 多附件上传 + Sentinel 标记防截断提取）。

### Phase 2：CDP 精准查额、75% 轮换与 0-Token 单测闭环（预计 1–1.5 小时）
- [ ] 实现 `web-bridge/cdp_usage.py`（后台 `/usage` 实时读取、`auth_expired` 识别、限流缓存即时失效、`fcntl.flock` + `os.replace` 原子状态写入）。
- [ ] 实现 `web-bridge/web_dev_loop.py`：
  - `AccountPoolManager`（75% 双阈值自动切号、结构化 `handoff.md` 生成、全池耗尽返回 `exit 3`）；
  - `--mode dev`（Git 检查点、`git apply` 容错阶梯、格式错误重试与业务轮次分离、独立进程组超时与 `killpg` 清理、头尾报错截断、超限返回 `exit 2`）；
  - `--mode fix-cua`（多附件上传 Playwright 失败截图 + 增量 diff）与 `--mode audit`（`diff`/`full`，全仓允许 `--compress`，发现 P0 返回 `exit 4`）。

### Phase 3：Antigravity 委派规则与 Mock 自动化测试（预计 30 分钟）
- [ ] 编写 `AGENTS.md` 委派规则模板，定死各退出码（`0/1/2/3/4/5`）下 `agy` 的确定性动作（含 `exit 2` 升格 `neon --effort xhigh`、`exit 5` 提示缩小 `--include` 范围）。
- [ ] 编写 `tests/test_web_bridge.py`：覆盖引擎路由、Secretlint 阻断、Mock CDP 74%/76% 切号状态机、全池耗尽 `exit 3`、`git apply` 容错与回滚。

### Phase 4：可选超大仓 `remote-mcp` 与端到端验收（预计 45 分钟）
- [ ] 实现可选引擎 `web-bridge/engines/remote_mcp.py`（仅 `subprocess` 调用外部 `gemlatch >= v0.5.2`）、空 `allowlist.toml`（附实测拒绝执行验证）与 `start_remote_tunnel.sh`（干净 `git worktree` 单向同步 + Cloudflare WAF `AS15169` + 高熵路径密钥）。
- [ ] 在真实非涉密项目完成零公网端到端闭环验收。

---

## 6. 上线前验收红线清单

- [ ] **零公网与零弹窗验收**：断开一切公网隧道，仅用默认 `local-cdp` 跑通完整开发、单测循环、CUA 截屏回传与 Diff 审计，确认 **0 公网监听、0 Allow 弹窗**。
- [ ] **安全隔离验收**：核验 Chrome CDP 仅监听 `127.0.0.1` 且无 `--remote-allow-origins=*`；Profile 与临时 XML 位于仓库外 `0700` 目录且任务结束后无残留；含测试密钥文件时 Secretlint 阻断返回 `exit 1`。
- [ ] **75% 自动换号验收**：Mock 与实盘演练单号跨过 75% 时自动生成 `handoff.md` 并无感切至下一个家庭号续跑。
- [ ] **超大仓模式验收（若启用 `remote-mcp`）**：验证空 `allowlist.toml` 实测拒绝所有命令执行、非 Google 来源访问隧道返回 `403`、worktree 无 `.env` 与私钥。
- [ ] **额度降幅验收**：对比基线功能开发任务，确认 `agy` Token 消耗降低 **≥ 75%**。
