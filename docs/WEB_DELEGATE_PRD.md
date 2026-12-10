# 产品需求文档（PRD）：`agy-web-bridge` 双引擎联合开发桥（v2.1）

- **文档版本**：v2.1（对齐双引擎架构：默认零公网 `local-cdp` + 可选超大仓 `remote-mcp`）
- **关联计划与手册**：`docs/WEB_DELEGATE_PLAN.md`
- **关联技术规格**：`docs/WEB_DELEGATE_SPEC.md`
- **目标平台**：macOS（Antigravity CLI/IDE + Google Chrome + `Repomix`；超大仓可选外部 `gemlatch` + Cloudflare WAF / 自建 VPS）

---

## 1. 背景与问题定义

在基于 Google AI Pro / 家庭组订阅的本地研发工作流中，存在四个核心痛点：

1. **配额结构失衡**：Antigravity (`agy`) 周配额容易触顶，而多个家庭号下的 Gemini Web 端（默认 `high` 思考强度的 Gemini 4 Neon）额度高度充裕。
2. **公网暴露安全顾虑**：远程 Custom MCP 方案强制要求公网 HTTPS 端点，日常中小型项目并不值得为此长期暴露本机隧道。
3. **自动化与弹窗冲突**：直接通过远程 MCP 改文件或跑命令会反复触发 Gemini 网页端 Allow / Deny 确认卡，导致无人值守中断。
4. **CUA 测试缺口**：Gemini Web 无本机 GUI 操控能力，Chrome Ask Gemini 有每日 20 次配额上限且会因表单确认暂停，本地服务拉起与 Playwright CUA 回归测试必须由 `agy` 承担。

---

## 2. 产品目标与非目标

### 2.1 产品目标（Goals）
- **单一入口**：开发者全程在 Antigravity (`agy`) 提需求，委派、单测修复循环、家庭号切换与代码审计自动流转。
- **默认彻底零公网**：常规开发默认走 `local-cdp`（`Repomix` + Secretlint + 本地 Chrome CDP），**0 公网端口、0 隧道、0 Developer Mode 门槛**；仅超大单仓时支持显式切换至只读 `remote-mcp`，绝不静默暴露公网。
- **最大化额度卸载**：将 **85% 以上**的高 Token 消耗（读仓、常规架构决策、代码生成、单测修复循环、Playwright 脚本编写、CUA 失败看图诊病、代码审计）卸载至 Gemini Web 家庭号池。
- **全程零弹窗 + 75% 精准自动切号**：Web 端仅产出补丁或报告，由本地脚本 0-Token 驱动单测循环；通过 CDP 直读 `gemini.google.com/usage` 官方实时百分比，在 5h 或周额度达到 **75%** 时自动无感切号并携带 `handoff.md` 接力。

### 2.2 非目标（Non-Goals）
- **不替代 `gemini-agy-bridge`**：两者为独立姊妹仓库，方向互补。
- **不合并或分发 `gemlatch` 代码/二进制**：`gemlatch` 为 `GPL-3.0-only`，本 MIT 仓库仅在可选 `remote-mcp` 模式下通过独立外部进程（`subprocess`）调用用户自行安装的 CLI。
- **不存密码/Cookie**：不开发自动登录爬虫，登录态仅存于仓库外隔离 Chrome Profile。
- **首版不适配 Windows**。

---

## 3. 核心用户场景

- **场景 A（日常开发与 0-Token 单测闭环，默认零公网）**：开发者在 `agy` 提需求 → `agy` 调用 `web_dev_loop.py --mode dev --engine auto` → 默认走 `local-cdp`（`Repomix` 打包上传）让 Gemini Web 产出 `unified diff` → 本地脚本容错 `git apply` 并跑本机 `pytest`/`npm test`，失败则自动截取头尾报错栈回传 Web 修复至全绿（0 弹窗、0 `agy` Token、0 公网端口）。
- **场景 B（Playwright CUA 失败看图诊病）**：单测全绿后 `agy` 起本地服务跑 `npx playwright test --screenshot=only-on-failure`；失败时调用 `web_dev_loop.py --mode fix-cua --attach <截图>`，将失败截图与增量代码一并上传 Gemini Web 视觉管道产出修复补丁。
- **场景 C（家庭号 75% 精准轮换）**：当活跃家庭号 5h `Current usage` 或 `Weekly limit` 达 75%（或遇限流）时，自动生成含“已排除无效尝试”的 `handoff.md` 并无缝切至下一个健康家庭号继续迭代。
- **场景 D（代码与项目审计）**：提交前自动执行 `--mode audit --scope diff` 做增量二审（有 P0 则 `exit 4` 阻止提交）；定期手动执行 `--mode audit --scope full`（允许 `--compress` 压缩骨架）做全仓体检。
- **场景 E（超大仓切换 & 极难 Bug 升格）**：仓库超 500K Tokens 时优先提示 `--include` 聚焦目录或手动启用 `remote-mcp`（返回 `exit 5`）；同一问题连续 3 轮修不好（返回 `exit 2`）时，`agy` 升格 `--effort xhigh`（或 Claude 池）仲裁。

---

## 4. 功能需求清单

| 编号 | 模块 | 优先级 | 需求描述 | 验收标准（AC） |
| :--- | :--- | :--- | :--- | :--- |
| **FR-1** | 家庭号登记与管理（`account_mgr.py`） | P0 | 提供 `add [--with-mcp]`、`onboard --all`、`list`、`check`、`enable/disable/remove`；自动分配 `127.0.0.1` 空闲 CDP 端口与仓库外 `0700` Profile 目录，默认仅需登录即可入池（无需 Developer Mode）。 | 新加 1 个家庭号 ≤ 1 分钟；配置零密码；`list` 实时展示 5h 与周百分比。 |
| **FR-2** | 双引擎调度与默认零公网引擎（`local-cdp`） | P0 | 抽象 `WebDispatchEngine` 接口；`--engine auto` 默认走 `Repomix` + Secretlint（Fail-Closed）+ 本机 CDP 上传，编码模式阈值 500K Tokens，超限绝不静默开公网（返回 `exit 5`）；支持 Sentinel 校验标记防输出截断。 | 断开公网隧道仍可跑通全流程；含模拟密钥时阻断返回 `exit 1`；无截断残缺补丁误落盘。 |
| **FR-3** | CDP 实时查额与 75% 无感轮换（`cdp_usage.py`） | P0 | 通过 CDP 读取 `/usage` 真实 5h 与周百分比，区分 `auth_expired` 与 `cooldown`，限流立即作废缓存，`accounts_state.json` 加文件锁原子写入；达 75% 自动生成 `handoff.md` 切号，全池耗尽返回 `exit 3`。 | 单次读取 < 2s、0 Token；Mock 74%/76% 切号与并发写入零损坏。 |
| **FR-4** | 0-Token 本地单测闭环（`web_dev_loop.py --mode dev`） | P0 | Git 检查点、`git apply` 容错阶梯（格式错误重试与业务轮次分离）、独立进程组执行 `pytest`/`npm test`（带超时与 `killpg` 清理）、头尾报错截断自动回传，超限返回 `exit 2`。 | 整个单测修复循环 `agy` 消耗 0 Token、0 Allow 弹窗、无僵尸子进程残留。 |
| **FR-5** | CUA 多模态修复与代码审计（`fix-cua` / `audit`） | P0/P1 | `--mode fix-cua` 支持多附件上传（截图 PNG + 增量代码）；`--mode audit` 支持 `diff`（增量）与 `full`（全仓可压缩），输出 P0/P1/P2 报告，含 P0 返回 `exit 4`。 | 截图成功进入 Web 视觉管道产出修复 diff；存在 P0 时阻断自动提交。 |
| **FR-6** | 可选超大仓引擎（`remote-mcp`）与 `AGENTS.md` 规则 | P1 | 仅用户显式启用时通过 `subprocess` 调用外部只读 `gemlatch >= v0.5.2` + 空 `allowlist.toml` + 干净 worktree + WAF 隧道；提供 `AGENTS.md` 定死所有退出码（`0/1/2/3/4/5`）对应动作。 | 空 `allowlist.toml` 实测拒绝所有执行；非 Google 访问返回 `403`。 |

---

## 5. 非功能需求

- **安全性**：
  - 本地 Chrome 调试强制 `--remote-debugging-address=127.0.0.1`，严禁 `--remote-allow-origins=*`；Profile 与临时 XML 存于仓库外非云同步 `0700` 目录，任务结束与进程启动时双重清扫。
  - Secretlint 采用 **Fail-Closed** 阻断策略；`accounts.local.json`、`accounts_state.json`、`secret.key` 全部纳入 `.gitignore`。
  - 可选 `remote-mcp` 必须同时具备高熵路径密钥 + Cloudflare WAF（`AS15169` + 限流）或自建 VPS 防火墙。
- **稳定性**：`git apply` 失败完整回滚；超时测试强制 `killpg` 清理子进程树。
- **成本效率**：在标准中等功能开发基线任务上，相比纯 `agy` 开发，`agy` 侧 Token 消耗降低 **≥ 75%**。
