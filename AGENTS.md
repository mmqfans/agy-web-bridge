# Antigravity (`agy`) 联合开发委派规则（`agy-web-bridge` v2.1）

本规则用于将 85% 以上的高 Token 消耗工作（全仓读码、常规架构决策、代码生成、单测迭代修复、代码审计与 CUA 失败视觉诊断）自动卸载至 Gemini Web 家庭号池，确保全程 **0 弹窗、默认零公网**。

## 1. 默认委派边界

- **必须优先委派给 Web 端（禁止 `agy` 自行全仓扫读）**：
  - 多文件代码阅读、新功能实现、模块重构、复杂 Bug 排查与单元测试编写。
  - 执行命令（等待期间 `agy` 消耗 0 Token）：
    ```bash
    python3 /path/to/agy-web-bridge/web-bridge/web_dev_loop.py \
      --repo <PROJECT_ROOT> \
      --mode dev \
      --engine auto \
      --task-file <TASK_MD> \
      --test-cmd "<pytest -q 或 npm test>"
    ```
- **仅由 `agy` 在本机直接执行的任务**：
  - 拉起本地 dev server（绑定 `127.0.0.1`）并运行 Playwright CUA / E2E 测试：`npx playwright test --screenshot=only-on-failure`。
  - 仅在 `web_dev_loop.py` 返回退出码 `2` 时，升格使用 `--effort xhigh`（或切换 Claude/3P 池）进行硬骨头仲裁拍板。

## 2. CUA 失败截屏回传规则

当 Playwright CUA 测试失败时，**禁止 `agy` 自行反复猜代码修复**。必须收集失败截图路径与精简 Console/网络报错，立即回传 Web 端看图出补丁：

```bash
python3 /path/to/agy-web-bridge/web-bridge/web_dev_loop.py \
  --repo <PROJECT_ROOT> \
  --mode fix-cua \
  --engine auto \
  --task-file <CUA_FAILURE_MD> \
  --attach <FAILURE_SCREENSHOT_PNG> \
  --test-cmd "<pytest -q 或 npm test>"
```

## 3. 提交前强制增量审计

每次 `git commit` 前必须执行只读增量交叉审查：

```bash
python3 /path/to/agy-web-bridge/web-bridge/web_dev_loop.py \
  --repo <PROJECT_ROOT> \
  --mode audit \
  --scope diff \
  --engine auto
```

仅当返回退出码 `0`（无 P0 阻塞问题）时，方可执行 `git commit`。

## 4. 全量退出码确定性动作表

| 退出码 | 语义 | `agy` 必须执行的确定性动作 |
| :--- | :--- | :--- |
| `0` | 成功 | 继续下一步（跑 Playwright CUA 或执行 `git commit`） |
| `1` | 环境异常 / 参数错误 / `SECRETLINT_BLOCKED` / 账号掉登录 | **立即停止**，严禁自动重试；若 stderr 含 `SECRETLINT_BLOCKED`，立刻提示用户脱敏或检查 `.gitignore` |
| `2` | 业务单测连续超限未修通（`ESCALATE_TO_AGY_XHIGH`） | 升格使用 `--effort xhigh`（或 Claude 池）拍板定方案，拍板后仍可交回 Web 落地 |
| `3` | 全部家庭号均达 75% 或冷却（`POOL_EXHAUSTED`） | 暂停并向用户展示各号实时百分比与重置时间，等待人工确认是否动用缓冲或切 `agy` |
| `4` | 审计发现 P0 阻塞问题（`--mode audit`） | 阻止 `git commit`，将 P0 报告自动回传 `--mode dev` 修复后复审 |
| `5` | 编码上下文超 500K 且未启用 `remote-mcp` | **严禁静默开公网隧道**；优先加 `--include <子目录glob>` 缩小范围重试，或请用户手动启动 `start_remote_tunnel.sh` |
| `6` | 需要人工介入（`NEEDS_HUMAN`，如登录/CAPTCHA/权限卡） | 暂停自动化并提示用户在对应隔离 Chrome 窗口完成验证后重试 |
