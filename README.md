# Coding Agent

面向 Python / FastAPI 项目的**可验证编程智能体（Verifiable Coding Agent Harness）**。

系统将自然语言开发需求转化为**经测试与审查验证的补丁产物（`delivery.patch`）**：不把模型的“自称完成”视为通过，所有代码修改在独立工作副本与离线受限 Docker 容器中执行验收，经可选的独立只读 Reviewer 审查后交付补丁，且绝不直接覆盖或污染原仓库。CLI 与 React Web 运行台共用同一套异步任务 API。

---

## 核心特性

- **确定性验收与修复闭环**：基于 LangGraph `StateGraph` 编排“上下文组装 → 模型决策 → 单工具执行 → 冻结验收门禁 → 失败自动续修”，验收结果强绑定当前工作区内容摘要（`workspace_revision`）；支持流式工具参数 JSON 截断的有界协议自愈重试。
- **离线容器级执行沙箱**：命令与测试默认运行于受限 Docker 容器（`--network none` 断网、非 root 用户、`--read-only` 只读根文件系统、`--cap-drop=ALL`、CPU / 内存 / PIDs 配额与严格环境变量白名单），`.git` 元数据与可信验收脚本只读挂载。
- **持久化异步调度与幂等断点续跑**：FastAPI + Celery + Redis 派发任务，PostgreSQL 持久化会话/事件/工具账本与 LangGraph Checkpoint；以租约锁与进程文件锁防止并发重入，高风险写操作支持人工审批暂停（HITL），重启恢复前自动比对文件哈希避免补丁重复应用，未知副作用转入 `needs_attention` 人工核对。
- **全请求上下文工程（Context Engineering）**：统一核算 System Prompt、原生工具 JSON Schema 与对话历史预算，硬性钉住原始/最新用户需求；长命令输出落盘并提取“首尾 + 中间报错关键帧 + 独立日志引用”，支持 `read_run_log` 按行分段回读；多轮修复自动将旧失败轮次折叠为结构化摘要。
- **渐进式工具生态与只读子代理审查**：统一参数校验（Pydantic / JSON Schema），支持按需加载内置工程 Skills、接入 MCP（`stdio`）接口契约服务，以及上下文与权限完全隔离的只读 `Reviewer` 子代理（按代码版本与证据摘要复用审查结果）。
- **端到端可观测性（OTLP / Langfuse）**：内置轻量级 Trace 记录器，按 `run_id` 聚合多次恢复尝试（`run.attempt`），严格剥离人工审批等待（`approval.wait`）与活跃执行耗时，自动识别同版本连续重复调用的无进展信号，支持一键通过 OTLP/HTTP 导出至自托管 Langfuse。

---

## 系统架构

```mermaid
flowchart TB
  cli["CLI (review-agent agent)"]
  web["React Web Console (SSE)"]
  api["FastAPI TaskService API"]
  pg[("PostgreSQL<br/>Sessions / Runs / Events / Checkpoints")]
  redis[("Redis Broker")]
  worker["Celery Prefork Worker<br/>(Lease + File Lock)"]
  graph["Coding StateGraph (LangGraph)"]
  ctx["ContextAssembler<br/>(Budget Guard + Log Compaction)"]
  tools["ToolRegistry + Approval Gate"]
  skill["On-Demand Skills"]
  mcp["MCP Client (stdio)"]
  reviewer["Read-Only Reviewer Subagent"]
  trace["OTLP Trace Exporter → Langfuse"]

  subgraph sandbox["Docker Task Sandbox (--network none, non-root, read-only rootfs)"]
    proc["Isolated Commands & Pytest Acceptance"]
  end

  cli --> api
  web --> api
  api --> pg
  api -->|"publish run_id"| redis
  redis --> worker
  worker -->|"execute_run_attempt"| graph
  graph --> ctx
  graph --> tools
  tools --> skill
  tools --> mcp
  tools -->|"bind-mount workspace copy"| proc
  graph -->|"delivery review gate"| reviewer
  graph -->|"thread_id = run_id"| pg
  worker -.->|"spans & metrics"| trace
```

详细模块边界与恢复核对机制见 [架构说明](docs/architecture.md)。

---

## 评测基准与消融实验

评测语料库（[`eval/manifests/formal.json`](eval/manifests/formal.json)）包含 **32 道冻结任务**（L1 简单 10 题、L2 中等 12 题、L3 困难 10 题），由 **16 道 `Starlette` / `FastAPI` / `SQLModel` 官方仓库真实历史 Issue/PR**、12 道保留题及 4 道跨层原子性/批处理定制题组成。

每道题均在同一断网评测镜像中通过预检（`eval-preflight`）：验证初始快照在可见测试与独立隐藏验收下均失败、参考补丁两项均通过、存量回归检查均通过。**`Pass@1` 主指标要求**：单次运行状态为 `succeeded`、产出的 `delivery.patch` 在干净初始快照上 `git apply` 成功、修改路径不越界，且通过容器内的独立隐藏验收脚本。

### 1. Harness 三组消融对照（32 题 × 3 组 = 96 次真实模型运行）

模型统一使用官方 `deepseek-flash`（原生工具调用协议），固定容器镜像摘要、上下文预算与任务快照：
- **`Baseline`**：仅接收干净源码快照与需求说明，不挂载可见测试文件，关闭自动验收与修复闭环、Skills 与 Reviewer；
- **`Test Loop`**：挂载冻结可见测试并开启自动验收与失败修复闭环（L1/L2 上限 24 步/2 轮修复，L3 上限 36 步/3 轮修复）；
- **`Full Harness`**：在 `Test Loop` 基础上开启按需 Skills 与交付前独立只读 Reviewer 门禁。

| 对照组（32 道题） | Pass@1 | 分层通过（L1 / L2 / L3） | 平均工具调用 | 平均单任务耗时 | 单任务峰值估算成本 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Baseline** | 22 / 32（68.8%） | 9/10 · 7/12 · 6/10 | 22.00 | 22.71 秒 | ¥0.2416 / $0.0362 |
| **Test Loop** | 23 / 32（71.9%） | 10/10 · 8/12 · 5/10 | **18.81（-14.5%）** | **18.70 秒（-17.7%）** | **¥0.1900（-21.4%）** / $0.0285 |
| **Full Harness** | **27 / 32（84.4%）** | **10/10 · 11/12 · 6/10** | 21.78 | 21.89 秒 | ¥0.2568 / $0.0385 |

**关键实验结论与归因：**
- **效率与质量双增益**：引入自动验收闭环（`Test Loop`）在提升通过率的同时减少了模型盲目探测，平均耗时降低 **17.7%**、峰值成本降低 **21.4%**；叠加 Skills 与独立 Reviewer（`Full Harness`）后，相对 `Test Loop` **净赢回 4 道题且 0 回退**（L2 中等复杂度题通过率由 66.7% 跃升至 **91.7%**），整体较 `Baseline` 提升 **+15.6 个百分点**。
- **全量失败归因与协议自愈验证**：96 次运行中的 24 次未通过交付全部具有明确归因——17 次触及步数上限（`step_budget`，主要集中于多文件上游库检索）、7 次未通过独立隐藏边界验收（`verification`）。运行期 Trace 共捕获 **9 次**模型流式工具参数 JSON 截断（`invalid_tool_arguments`），全部经有界协议重试提示自动恢复，**因协议解析异常导致的任务中断由优化前的 9 次降至 0 次**。
- **完整可复算数据**：[2026-11-28 正式消融记录](docs/validation/eval-formal-20261128.json) · [语料预检记录](docs/validation/eval-corpus-20261128.json) · [优化前基线诊断对照](docs/validation/eval-formal-20261126.json) · [6 题试点记录](docs/validation/eval-pilot-20261125.json) · [评测复现说明](eval/README.md)

### 2. 多轮失败续修的上下文压缩实测

在 6 道冻结任务的受控续修实验中，开关两侧先注入完全相同的 3 轮失败验收与完整 `pytest` 报错日志，再交由 `deepseek-flash` 独立完成后续修复与补丁交付：
- 压缩开启/关闭两侧均 **6/6（共 12/12）** 成功交付并通过独立隐藏验收；
- 开启上下文折叠摘要与长输出裁剪后，**首个续修请求的真实输入 Token 均值由 6,107 降至 4,154（降低 32.0%）**，无模型回放的序列化请求字节数降低 **33.9%**（22,856 → 15,119 bytes）。
- **实验记录**：[真实模型续修记录](docs/validation/context-repair-real-20261126.json) · [确定性回放记录](docs/validation/context-repair-replay-20261125.json) · [自然长任务配对记录](docs/validation/eval-context-20261125.json)

---

## 可观测性与故障诊断（Langfuse）

开启 `REVIEW_AGENT_TRACING_ENABLED=true` 后，每次执行尝试会在本地生成仅含结构化元数据的 Trace（不泄露源码正文与密钥），并可通过 `uv run review-agent trace <RUN_ID> --langfuse` 经 OTLP/HTTP 推送至自托管或云端 Langfuse。

![Langfuse 修复时间线](docs/demos/langfuse-repair.png)

上图展示了自托管 Langfuse 接收的一次完整闭环 Trace：首次 `pytest` 验收失败 → 触发 `verification.repair` → 应用修复补丁 → 二次验收通过 → 登记 `delivery.register` 产物。系统同时提供覆盖**同版本重复调用耗尽步数、工具参数校验失败、容器命令超时**三类典型异常的一键复现实验，详见 [可观测性文档](docs/observability.md)。

---

## 任务模式与安全边界

### 三种冻结任务模式

任务创建时锁定 `task_mode`，运行期间不可越权切换；Reviewer 拥有独立上下文与只读工具集，旧代码版本的审查结论不会冒充新版本通过：

| 模式 | 适用场景 | 权限与交付物 |
| :--- | :--- | :--- |
| **开发 `develop`**（默认） | Bug 修复、新功能实现、同会话增量迭代 | 在独立副本修改代码、容器内执行验收、委派只读 Reviewer，最终生成 `delivery.patch`（不自动合并回原仓） |
| **只审查 `review`** | 审查原仓未提交改动（`workspace_changes`）或指定路径（`paths`） | 严格只读工具集，输出带文件/行号证据、已读范围与未覆盖项的结构化审查报告，不改代码、不跑项目脚本 |
| **只规划 `plan`** | 梳理复杂代码库实现、拆解改动方案与拟议测试 | 严格只读工具集，输出涉及文件、实施步骤、拟执行验证命令与不确定项清单 |

### 执行隔离边界说明

- **默认任务容器隔离（推荐）**：本机运行 API / Celery Worker 时默认启用 `docker` 执行后端（需预先构建 `Dockerfile.task`），工具命令与验收均在断网、非 root、只读根文件系统的受限容器中执行。
- **Compose 一键体验说明**：`compose.yaml` 一键 Demo 容器内未嵌套挂载宿主机 Docker Socket，其内置 worker 以 `host` 模式在应用容器内运行自带可信示例，仅用于快速体验 Web/CLI 交互流程，不等同于独立任务容器沙箱隔离。

---

## 快速开始

### 1. 无 Key 极速冒烟（约 10 秒，验证平台核心链路）

无需配置大模型 API Key 或外部数据库，使用脚本化假模型验证“仓库登记 → 隔离副本 → 工具补丁 → `pytest` 验收 → 下载 `delivery.patch` → 原仓零修改”完整闭环：

```bash
uv sync --frozen --extra dev
uv run --extra dev python scripts/fake-model-smoke.py
# 预期末尾输出：SMOKE OK
```

### 2. 全栈容器沙箱与断点恢复验证（PostgreSQL + Redis + Celery + Docker 沙箱）

验证 Alembic 迁移、PostgreSQL Checkpoint、Celery Prefork 派发、**写操作审批暂停期间重启 API/Worker 后的幂等续跑**、受限容器内 `pytest` 验收以及 SSE `Last-Event-ID` 断线续读（详见 [完整链路验证说明](docs/validation/fullstack-smoke.md)）：

```bash
docker build -f Dockerfile.task -t review-agent-task:dev .
docker compose -p smoke-coding up -d postgres redis
docker compose -p smoke-coding exec postgres createdb -U review_agent review_agent_smoke

REVIEW_AGENT_DATABASE_URL=postgresql+psycopg://review_agent:review_agent@127.0.0.1:5432/review_agent_smoke \
REVIEW_AGENT_CELERY_BROKER=redis://127.0.0.1:6379/14 \
  uv run --extra dev python scripts/fullstack-smoke.py --docker --report /tmp/fullstack-sandbox.json

docker compose -p smoke-coding down
```

### 3. 启动完整本地服务（CLI & Web 运行台）

#### 方式 A：Docker Compose 一键体验 Web 运行台

```bash
cp .env.example .env          # 填入 DEEPSEEK_API_KEY
docker compose up -d --build
bash scripts/compose-smoke.sh # 等待 API 健康检查就绪
open http://127.0.0.1:8000/   # 选择内置示例仓库提交需求，高风险写操作可在界面点击「允许」审批
```

#### 方式 B：本机开发模式（启用独立 Docker 任务容器沙箱）

```bash
cp .env.example .env          # 配置 DEEPSEEK_API_KEY 等参数
docker build -f Dockerfile.task -t review-agent-task:dev .
docker compose up -d postgres redis

# 初始化业务表与 LangGraph Checkpoint 表（详见 docs/deploy.md）
REVIEW_AGENT_DATABASE_URL=postgresql+psycopg://review_agent:review_agent@127.0.0.1:5432/review_agent \
  uv run alembic upgrade head

# 启动 API 与 Celery Worker 后，可通过浏览器访问 http://127.0.0.1:8000/ 或使用 CLI：
export REVIEW_AGENT_API_URL=http://127.0.0.1:8000
uv run review-agent agent --workspace <registered-workspace-id>
uv run review-agent agent --workspace <registered-workspace-id> --mode plan
uv run review-agent agent --workspace <registered-workspace-id> --mode review --review-path app.py --review-focus "接口与权限边界"
```

完整的本地仓库登记、Checkpoint 初始化、任务取消与故障核对指南请参考 [部署与运维手册](docs/deploy.md)。

---

## 测试与质量门禁

本地与 GitHub Actions CI（[`.github/workflows/ci.yml`](.github/workflows/ci.yml)，含 Python 单元测试、PostgreSQL + Redis 服务容器集成测试与前端构建检查）执行相同的检查命令：

```bash
# 后端单元测试与代码规范检查
uv sync --frozen --extra dev
REVIEW_AGENT_EXECUTOR_BACKEND=host uv run --extra dev pytest -q -rs
uv run --extra dev ruff check src tests

# 前端类型检查、单元测试与静态资源构建
npm --prefix frontend ci
npm --prefix frontend run typecheck
npm --prefix frontend test
npm --prefix frontend run build
```

---

## 文档导航

| 文档 | 说明 |
| :--- | :--- |
| [docs/architecture.md](docs/architecture.md) | 系统分层架构、Skills / MCP / Reviewer 职责边界与崩溃恢复核对规则 |
| [docs/observability.md](docs/observability.md) | 执行 Trace 结构、自托管 Langfuse 部署、OTLP 导出与三类异常信号复现 |
| [eval/README.md](eval/README.md) | 32 题分层语料库结构、断网容器预检、消融评测矩阵与续修压缩回放指南 |
| [docs/deploy.md](docs/deploy.md) | 本地 / Compose 部署步骤、Workspace 登记、数据库迁移、审批与取消操作 |
| [docs/validation/fullstack-smoke.md](docs/validation/fullstack-smoke.md) | PostgreSQL + Redis + Celery + 容器沙箱 + 审批重启恢复的可复现冒烟报告 |

<details>
<summary>兼容入口：早期 GitHub PR 静态审查 CLI</summary>

项目保留了早期独立的 GitHub PR 审查命令行入口（使用独立 SQLite 存储，不经过 Coding TaskService，也不会自动向 GitHub 发布评论）：

```bash
uv run review-agent review <github-pr-url>
```
</details>
