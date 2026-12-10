# 技术规格说明书（SPEC）：`agy-web-bridge` 双引擎架构（v2.1）

- **文档版本**：v2.1（评审修订版：全面修复 P0/P1 一致性、安全防线与工程边界）
- **关联 PRD**：`docs/WEB_DELEGATE_PRD.md`（v2.1）
- **关联计划与操作手册**：`docs/WEB_DELEGATE_PLAN.md`（v2.1）
- **运行环境**：macOS（Python 3.10+、Git、Google Chrome、`npx repomix`；仅超大仓模式额外需要用户自行安装的 `gemlatch >= v0.5.2` + `cloudflared` 或自建 VPS 隧道）

---

## 1. 双引擎设计概览与自动路由规则

本系统将底层通信层抽象为统一的 `WebDispatchEngine` 接口，屏蔽传输差异：

| 维度 | 引擎 A：`local-cdp`（默认 · 零公网） | 引擎 B：`remote-mcp`（可选 · 超大仓专用） |
| :--- | :--- | :--- |
| **底层机制** | 本地 `Repomix`（+ Secretlint）打包 + 本机 Chrome CDP 上传 | 外部只读 `gemlatch >= v0.5.2` + Cloudflare WAF / 自建 VPS |
| **公网暴露** | **0 公网端口、0 域名、0 隧道** | 按需启停公网 HTTPS（高熵路径密钥 + `AS15169` WAF + 限流） |
| **软阈值与适用场景** | 打包后 `<= 500,000` Tokens（留足安全余量，覆盖常规项目与指定模块） | 聚焦目录后仍超限的数十万行超大单仓 |
| **前置门槛** | 仅隔离 Chrome 登录家庭号（无需 Developer Mode） | 需 Developer Mode 4 项前提并绑定 Custom MCP |

### 自动路由策略（`--engine auto`，默认）
1. **默认走 `local-cdp`**：运行 `npx repomix`（尊重 `.gitignore`，开启 Secretlint **Fail-Closed** 检测）计算目标范围 Token 估算值。
2. 若估算 `<= 500,000` Tokens → 直接使用 `local-cdp`。
3. 若估算 `> 500,000` Tokens：
   - **只读审计模式（`--mode audit --scope full`）**：允许自动追加 `repomix --compress`（Tree-sitter 压缩骨架），压缩后 `<= 500,000` 则继续走 `local-cdp`。
   - **编码模式（`--mode dev` / `--mode fix-cua`）**：**禁止盲目启用 `--compress`**（剥离函数体会导致生成的 `unified diff` 上下文失真），优先检查是否可通过 `--include` 缩小目标目录；若仍超限：
     - 仅当配置中 `remote_mcp.enabled == true` 且本地隧道已运行 → 切换至 `remote-mcp`；
     - 否则**绝不静默打开公网端口**，直接返回 **`exit 5`** 并提示用户传 `--include <glob>` 或手动启动 `start_remote_tunnel.sh`。

---

## 2. 目录结构与 GPL-3.0-only 工程隔离红线

```text
agy-web-bridge/
├── README.md
├── .gitignore
├── NOTICE                         # 明确 MIT 协议与外部可选 GPL-3.0-only CLI 边界声明
├── web-bridge/
│   ├── account_mgr.py             # 家庭号登记、引导登录、体检与状态管理 CLI
│   ├── cdp_usage.py               # 双引擎共用：CDP 直读 /usage 实时百分比（带文件锁）
│   ├── web_dev_loop.py            # 0-Token 单测闭环、75% 切号、审计与 CUA 修复主控
│   ├── engines/
│   │   ├── __init__.py
│   │   ├── base.py                # WebDispatchEngine 抽象基类、EngineResult 与错误码
│   │   ├── local_cdp.py           # 默认零公网引擎：Repomix + Secretlint + CDP 多附件上传
│   │   └── remote_mcp.py          # 可选超大仓引擎：subprocess 封装外部只读 gemlatch
│   ├── accounts.example.json      # 双引擎与家庭号池配置模板（入库）
│   ├── accounts.local.json        # 本机实际配置（.gitignore 忽略）
│   ├── accounts_state.json        # 运行时状态缓存（.gitignore 忽略）
│   ├── allowlist.toml             # 空命令白名单（仅 remote-mcp 模式使用）
│   ├── start_local_chrome.sh      # 默认一键启动：仅拉起 127.0.0.1 隔离 Chrome（零公网）
│   ├── start_remote_tunnel.sh     # 可选启动：干净 worktree + 只读 gemlatch + cloudflared
│   ├── stop_web_bridge.sh         # 一键停止：清理进程组与临时目录
│   └── prompts/                   # 标准化 Prompt（dev_patch / audit / fix_cua / handoff）
├── tests/                         # 单元测试、Mock CDP 状态机与路由测试
└── docs/
    ├── WEB_DELEGATE_PLAN.md       # v2.1 架构计划与操作手册
    ├── WEB_DELEGATE_PRD.md        # v2.1 产品需求文档
    └── WEB_DELEGATE_SPEC.md       # v2.1 技术规格说明书
```

- **仓库外敏感目录（强制排除 iCloud/Dropbox 云同步，权限 `chmod 700`）**：
  - Chrome Profile：`~/.agy-web-bridge/profiles/<account_id>/`
  - 临时打包文件（`local-cdp`）：`~/.agy-web-bridge/tmp/repomix-<repo>-<pid>.xml`（`try/finally` + `atexit` 清理，且脚本启动时自动清扫超过 1 小时的残留旧文件）
  - 临时干净 Worktree（仅 `remote-mcp`）：`~/.agy-web-bridge/worktrees/<repo>-<pid>/`
- **GPL-3.0-only 隔离红线**：本仓为 MIT 协议，仅允许通过 `subprocess` 调用用户自行安装的 `gemlatch` 外部二进制；严禁 vendoring `gemlatch` 源码、导入其内部模块或随本仓打包分发其二进制。

---

## 3. 配置 Schema 与状态规范

### 3.1 `accounts.local.json`（完整 Schema）

```json
{
  "schema_version": 2,
  "default_engine": "auto",
  "switch_threshold_pct": 75,
  "usage_cache_ttl_sec": 120,
  "base_cdp_port": 9222,
  "profile_root": "~/.agy-web-bridge/profiles",
  "tmp_root": "~/.agy-web-bridge/tmp",
  "local_cdp": {
    "max_context_tokens": 500000,
    "allow_compress_in_audit": true,
    "secretlint_fail_closed": true,
    "upload_timeout_sec": 60,
    "response_timeout_sec": 300,
    "extra_ignore_patterns": [".env*", "*.pem", "*.key", "secrets.*", "*.sqlite*"]
  },
  "remote_mcp": {
    "enabled": false,
    "min_gemlatch_version": "0.5.2",
    "gateway_port": 3006,
    "shared_mcp_url_hint": "https://<your-cf-domain>/mcp/<43-char-key>"
  },
  "accounts": [
    {
      "id": "family-1",
      "cdp_port": 9222,
      "user_data_dir": "~/.agy-web-bridge/profiles/family-1",
      "mention": "",
      "priority": 1,
      "enabled": true
    }
  ]
}
```

### 3.2 `accounts_state.json`（`fcntl.flock` 排他锁 + 临时文件 `os.replace` 原子写入）

```json
{
  "accounts": {
    "family-1": {
      "status": "active",
      "current_usage_pct": 42,
      "current_reset_text": "resets 03:00 PM",
      "weekly_limit_pct": 18,
      "weekly_reset_text": "resets Mon",
      "last_checked_ts": 1796880000,
      "cooldown_until_ts": 0,
      "consecutive_errors": 0
    }
  }
}
```

状态枚举：`active`（可用）、`cooldown`（达 75% 或触发限流，默认冷却至重置时间或 30 分钟）、`auth_expired`（掉登录/触发验证码，**不参与自动冷却循环**，直接告警等待人工重新登录）、`disabled`（手动停用）。

### 3.3 空 `allowlist.toml`（仅 `remote-mcp` 模式）

```toml
# Intentionally empty: remote-mcp runs gemlatch in strict read-only mode.
allowed_commands = []
```

---

## 4. 核心子系统实现细节

### 4.1 统一引擎接口（`engines/base.py`）
- 接口签名：`dispatch(account, task_prompt_path, attachments: list[Path], repo_dir: Path, new_chat: bool, timeout_sec: int) -> EngineResult`
- `EngineResult` 字段：`ok: bool`、`raw_text: str`、`unified_diff: str | None`、`audit_report: dict | None`、`truncated: bool`、`error_code: str | None`（枚举：`RATE_LIMITED` / `AUTH_EXPIRED` / `NEEDS_HUMAN` / `UPLOAD_FAILED` / `TRUNCATED_OUTPUT` / `SECRETLINT_BLOCKED` / `CONTEXT_TOO_LARGE`）。

### 4.2 默认零公网引擎（`engines/local_cdp.py`）
1. **安全打包与 Secretlint Fail-Closed**：
   - 首轮调用 `npx repomix` 输出至 `~/.agy-web-bridge/tmp/repomix-<repo>-<pid>.xml`，强制开启 Secretlint；只要命中敏感信息立即中止并返回 `SECRETLINT_BLOCKED`（触发 `exit 1`，绝不静默跳过）。
   - 后续修复轮次采用增量上传：仅上传变更涉及文件或精简 `git diff` + 报错栈。
2. **多附件上传顺序**：依次附加代码上下文文件（XML/diff）与多模态附件（如 `--mode fix-cua` 传入的 Playwright 失败截图 PNG），上传超时（默认 60s）或超体积限制返回 `UPLOAD_FAILED`。
3. **输出完整性与防截断协议**：
   - Prompt 强制要求模型使用唯一 Sentinel 边界包裹补丁并在末尾输出结束校验标记：
     `<<<PATCH_BEGIN>>> ... <<<PATCH_END>>>` 与 `<<<END_OF_RESPONSE>>>`（审计模式使用 `<<<AUDIT_JSON_BEGIN>>> ... <<<AUDIT_JSON_END>>>`）。
   - 流式完成判定采用**双信号**：界面“停止生成”控件消失 **且** 输出文本静默 3 秒不再变化。
   - 若缺失 `<<<END_OF_RESPONSE>>>` 或边界不配对，判定 `truncated=True`（`TRUNCATED_OUTPUT`），自动发送一条续写指令或重试，严禁将残缺 diff 送入 `git apply`。

### 4.3 可选超大仓引擎（`engines/remote_mcp.py`）
- 启动前校验 `gemlatch --version >= 0.5.2`，通过 `subprocess` 调用外部 `gemlatch delegate`；
- **Worktree 单向同步约定**：所有 `git apply` 与本地单测均在**主工作区**执行；每轮主工作区成功应用补丁后，由 `remote_mcp.py` 将已跟踪的变更文件单向同步刷新至只读 worktree（严格排除 `.env*` 与未跟踪敏感文件），确保下一轮 Web 端读到最新代码且不产生写回竞态。

### 4.4 CDP `/usage` 实时读取与 75% 状态机（`cdp_usage.py` + `AccountPoolManager`）
1. 连接 `127.0.0.1:<cdp_port>` 复用或新建后台 `gemini.google.com/usage` 标签页，静默刷新提取 `Current usage`（5h）与 `Weekly limit`（周）百分比；若跳转登录页则立刻标为 `auth_expired`（不误判为 0% 或 100%）。
2. 收到引擎返回 `RATE_LIMITED` 时，**立即作废 120s 缓存**、将当前账号标为 `cooldown` 并无缝切至下一个健康账号重试当前轮次。
3. 切号或单任务超 3 轮时，自动生成结构化 **`handoff.md`（≤ 2 KiB）**：固定包含 `原始目标`、`已修改文件清单（git diff --stat）`、`最近报错摘要`、**`已排除的无效尝试`**（防新账号重复踩坑）。

### 4.5 0-Token 本地单测闭环（`web_dev_loop.py`）
1. **Git 检查点**：任务开始前保存未提交改动基线，任意异常可无损恢复。
2. **`git apply` 容错阶梯与轮次分离**：
   - 依次尝试：`git apply --check` → `git apply --check --recount --ignore-whitespace` → `git apply --check --3way`；
   - 仅当补丁格式/行号错误时，触发最多 **1 次快速格式重试**（附带精确冲突行上下文，**不计入业务单测修复轮次**）；冲突未解则回滚检查点。
3. **测试隔离进程组与头尾报错截断**：
   - 使用 `subprocess.Popen(..., start_new_session=True)` 执行 `--test-cmd`（默认超时 `180s`），超时或收到 `SIGINT`/`SIGTERM` 时通过 `os.killpg` 清理整个子进程树（杜绝残留开发服务器或 Playwright 僵尸进程）。
   - 测试失败时去除 ANSI 控制符，采用**“保留前 20 行 + 折叠中部堆栈 + 保留末尾 60 行汇总”**策略生成报错摘要进入下一轮；达到 `--max-rounds`（默认 3）仍未通过则返回 **`exit 2`**。

---

## 5. CLI 接口与全量退出码契约

### 5.1 `account_mgr.py`

| 命令 | 说明 |
| :--- | :--- |
| `account_mgr.py add <id> [--with-mcp]` | 分配 `127.0.0.1` 空闲 CDP 端口与 `0700` 隔离目录，拉起 Chrome 打开 `gemini.google.com` 与 `/usage`（加 `--with-mcp` 才额外开 `/devmode`），回车自动体检入池。 |
| `account_mgr.py onboard --all` | 逐个弹窗引导未就绪账号完成首次登录。 |
| `account_mgr.py list` | 表格输出所有家庭号 `id`、`cdp_port`、`5h%`、`weekly%`、`status`、`reset`。 |
| `account_mgr.py check [--id <id>]` | 巡检 CDP 连通性、登录态与 `/usage` 实时解析。 |
| `account_mgr.py enable\|disable\|remove <id>` | 上下线或移除账号（默认保留磁盘 Profile，加 `--purge` 才删目录）。 |

### 5.2 `web_dev_loop.py` 与全量退出码处理表

```bash
python3 web-bridge/web_dev_loop.py \
  --repo /path/to/project \
  --mode <dev|audit|fix-cua> \
  --task-file <task.md> \
  [--engine <auto|local-cdp|remote-mcp>] \
  [--include "src/**,tests/**"] \
  [--test-cmd "pytest -q"] \
  [--test-timeout 180] \
  [--scope <diff|full>] \
  [--attach /path/to/failure.png] \
  [--max-rounds 3]
```

| 退出码 | 精确语义 | `AGENTS.md` 规定的 `agy` 确定性动作 |
| :--- | :--- | :--- |
| `0` | 成功（单测全绿 / 审计无 P0 / CUA 补丁落盘并过单测） | 继续下一步（跑 Playwright CUA 或 `git commit`） |
| `1` | 环境异常、参数错误、Secretlint 阻断或全部账号掉登录 | 停止派单并向用户展示具体报错与修复指引 |
| `2` | 业务单测连续超限未修通（`ESCALATE_TO_AGY_XHIGH`） | 触发升格：`agy` 切换 `--effort xhigh`（或 Claude 池）深度仲裁 |
| `3` | 全部家庭号达 75% 或冷却（`POOL_EXHAUSTED`） | 暂停并向用户汇报各号实时百分比与重置时间，等待人工决策 |
| `4` | 审计发现 P0 阻塞项（仅 `--mode audit`） | 阻断 `git commit`，将 P0 报告自动回传 `--mode dev` 修复 |
| `5` | 编码上下文超 500K 且未启用 `remote-mcp`（`CONTEXT_TOO_LARGE`） | 禁止静默开隧道；缩小 `--include` 目录范围重试，或提示用户手动启动超大仓模式 |

---

## 6. 安全基线硬约束

1. **本地 Chrome CDP 防护（`start_local_chrome.sh` 强制参数）**：
   - 必须显式传入 `--remote-debugging-address=127.0.0.1` 与 `--remote-debugging-port=<port>`；
   - **严禁传入 `--remote-allow-origins=*`**；
   - `--user-data-dir` 必须指向 `~/.agy-web-bridge/profiles/<id>`（`chmod 700`，排除云同步）。
2. **可选 `remote-mcp` 防护（仅显式启用时生效）**：
   - `gemlatch` 仅绑定 `127.0.0.1:3006`，严禁 `--enable-shell-exec` 与 `--unrestricted-fs`；
   - 公网必须同时具备 **43 字符高熵路径密钥** + **Cloudflare WAF 规则** `(not ip.geoip.asnum eq 15169) or (not starts_with(http.request.uri.path, "/mcp/"))` + 速率限制（120 req/min），或改用自建 VPS + WireGuard + Caddy 防火墙；
   - 上线前必须实测验证：空 `allowlist.toml` 在目标 `gemlatch` 版本下拒绝所有命令执行。

---

## 7. 自动化测试与验收基线（`tests/test_web_bridge.py`）

1. **双引擎路由测试**：验证 `<= 500K` 走 `local-cdp`；编码模式超限不压缩且未开隧道返回 `exit 5`；全仓审计超限自动 `--compress`。
2. **安全拦截测试**：模拟含 API Key 文件触发 Secretlint Fail-Closed 返回 `exit 1`；验证临时 XML 在异常退出后可被清扫。
3. **Mock CDP 75% 切号与并发锁测试**：模拟 `/usage` 返回 `74%`（继续）与 `76%`（切号生成 `handoff.md`）、跳转登录页标为 `auth_expired`、429 限流作废缓存、多进程并发写 `accounts_state.json` 零损坏、全池耗尽返回 `exit 3`。
4. **补丁与进程组测试**：验证 Sentinel 缺失触发 `TRUNCATED_OUTPUT`、`git apply` 容错阶梯与失败回滚、超时子进程树被 `killpg` 完整清理。
5. **额度降幅统计口径**：选取 3 个标准中等功能开发任务，分别记录纯 `agy` 与 `agy + web-bridge` 的 `agy` 侧 Token 消耗，验收降幅 `>= 75%`。
