# Coding Agent

面向 Python / FastAPI 项目的**可验证编程智能体平台（Verifiable Coding Agent Harness）**。

系统将自然语言开发需求转化为**经测试与审查验证的补丁产物（`delivery.patch`）**：不把模型的“自称完成”视为通过，所有代码修改在独立工作副本与离线受限 Docker 容器中执行验收，支持按需编排只读专家子代理（`Explorer` / `Planner` / `Reviewer`）与可治理的跨任务工程记忆，经独立审查后交付补丁，且绝不直接覆盖或污染原仓库。CLI 与 React Web 运行台共用同一套异步任务 API。

---

## 核心特性

- **确定性验收与修复闭环**：基于 LangGraph `StateGraph` 编排“上下文组装 → 模型决策 → 工具执行 → 冻结验收门禁 → 失败自动续修”，验收结果强绑定当前工作区内容摘要（`workspace_revision`）；支持流式工具参数 JSON 截断的有界协议自愈重试。
- **按需多专家协作与统一预算账本（Opt-in）**：在主 `Coder` 之外提供严格只读的 `Explorer`（源码/测试定位，支持受控并行批次）、`Planner`（编辑前实施规划，可选受限公开文档检索）与交付前 `Reviewer`。所有角色共享单笔事务级的模型调用预占与全 Run 调用硬顶，Run 创建时冻结有效配置，子任务引用自动按实际读取记录核验文件路径与行号。
- **可治理的工作区工程记忆与异步反思（Opt-in）**：提供 PostgreSQL 持久化的工作区级工程记忆库（`preference` / `repo_fact` / `episodic_fix` / `review_rule` / `reference`），按角色隔离可见性，读取时实时比对关联文件 SHA-256 哈希自动降级过期条目；支持旧文件记忆预览导入、人工确认/拒绝/归档治理，以及 Run 终态后由 Celery Beat/Worker 驱动的异步反思沉淀。
- **离线容器级执行沙箱**：命令与测试默认运行于受限 Docker 容器（`--network none` 断网、非 root 用户、`--read-only` 只读根文件系统、`--cap-drop=ALL`、CPU / 内存 / PIDs 配额与严格环境变量白名单），`.git` 元数据与可信验收脚本只读挂载。
- **持久化异步调度与幂等断点续跑**：FastAPI + Celery + Redis 派发任务，PostgreSQL 持久化会话、事件、工具账本、编排日志与 LangGraph Checkpoint；以租约锁与进程文件锁防并发重入，高风险写操作支持人工审批暂停（HITL），重启恢复前自动比对文件哈希并支持工具账本到父消息的幂等补写，未知副作用转入 `needs_attention` 人工核对。
- **全请求上下文工程与渐进式工具生态**：统一核算 System Prompt、原生工具 Schema 与历史预算，长命令输出落盘并支持 `read_run_log` 分段回读，多轮失败自动折叠摘要；统一 Pydantic 参数校验，支持按需加载内置工程 Skills 与接入 MCP（`stdio`）接口契约服务。
- **端到端可观测性（OTLP / Langfuse）**：内置元数据级 Trace 记录器，按 `run_id` 聚合多次恢复尝试（`run.attempt`）与专家子任务（`subagent.explorer` / `subagent.planner`），严格剥离人工审批等待耗时，自动识别无进展重复调用，支持一键经 OTLP/HTTP 导出至自托管 Langfuse。

---

## 系统架构

```mermaid
flowchart TB
  cli["CLI (review-agent agent)"]
  web["React Web Console (SSE / Specialist & Memory Panels)"]
  api["FastAPI TaskService API<br/>(Runs / Subtasks / Workspace Memories)"]
  pg[("PostgreSQL<br/>Sessions / Runs + Orchestration Journal<br/>Workspace Memories / Checkpoints")]
  redis[("Redis Broker")]
  worker["Celery Prefork Worker<br/>(Lease + File Lock)"]
  beat["Celery Beat<br/>(scan_dispatch_pending / scan_reflections)"]
  graph["Coding StateGraph (LangGraph)"]
  ctx["ContextAssembler<br/>(Budget Guard + Log Compaction)"]
  tools["ToolRegistry + Approval Gate"]
  specialists["Read-Only Specialists<br/>(Explorer Serial/Parallel · Planner)"]
  websearch["Allowlisted Public Docs Search<br/>(Optional, Planner Only)"]
  memory["EngineeringMemory + Async Reflection<br/>(SHA-256 Freshness Check)"]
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
  beat -->|"periodic scan"| redis
  redis --> worker
  worker -->|"execute_run_attempt"| graph
  worker -.->|"reflect_run_memory"| memory
  graph --> ctx
  graph --> tools
  graph --> memory
  tools --> specialists
  specialists -.->|"opt-in allowlist"| websearch
  tools --> skill
  tools --> mcp
  tools -->|"bind-mount workspace copy"| proc
  graph -->|"delivery review gate"| reviewer
  graph -->|"thread_id = run_id"| pg
  worker -.->|"spans & metrics"| trace
```

详细模块边界与恢复核对机制见 [架构说明](docs/architecture.md)，多智能体协作与记忆系统设计详见 [多智能体与跨任务记忆方案 V2](docs/multi-agent-memory-plan-v2.md)。

---

## 多专家协作与工作区工程记忆

新能力全部采用 **Opt-in（按需启用）** 设计：未开启时默认严格保持原有执行链路、工具集与文件记忆行为，兼容历史 Run 与既有客户端。

### 1. 多角色权限边界与协作方式

| 角色 | 触发方式 | 权限边界 | 产物与校验机制 |
| :--- | :--- | :--- | :--- |
| **Coder（主代理）** | 默认执行主体 | 唯一可修改工作副本、运行命令、触发人工审批与提出记忆候选的角色 | 经容器验收与可选审查后交付 `delivery.patch` |
| **Explorer（定位专家）** | `develop` 模式下开启 `explorer`，由 Coder 调用 `delegate_explore`（相邻调用支持并发批次，默认并发 1，最高 4） | 独立上下文，严格只读源码/搜索/Git/AST 工具白名单，无写权限、无命令执行权限 | 返回结构化定位报告（`answer`、`evidence`、`related_tests`、`unchecked`、`based_on_revision`），引用行号按本次实际 `read_file` 记录核验，越界引用自动剔除并记入 `unchecked` |
| **Planner（规划专家）** | `planner` 设为 `on_demand`（按需调用 `delegate_plan`）、`auto`（长需求 ≥ 600 字自动前置规划）或 `always`（编辑前自动规划） | 独立上下文，严格只读；仅在显式开启联网与包白名单时可调用 `web_search` 查询公开包文档 | 返回结构化 `ExecutionPlan`（目标文件、实施步骤、拟议验证命令、不确定项与外部链接）；拟议命令仍由 Coder 走现有审批流程 |
| **Reviewer（审查专家）** | `develop` 交付门禁或独立 `review` 模式 | 独立上下文与只读工具集，按 `workspace_revision` 与证据摘要复用结论 | 输出结构化审查报告与 finding 处置记录，旧版本通过结论不会冒充新版本 |

**预算与崩溃恢复保障**：
- **配置冻结与幂等**：创建 Run 时将有效编排配置（角色开关、各角色步数、全 Run 调用总量 `total_calls`、记忆与联网策略）冻结写入 `runs.orchestration`；相同幂等键重试复用首次快照，显式参数变化触发冲突保护。
- **统一模型调用预占**：Coder、Explorer、Planner、Reviewer 与协议纠错经同一事务型入口按稳定 `invocation_id` 预占调用额度；响应持久化后仅结算一次，异常中断且无法确认是否出站的请求标记为 `unknown` 防止重复计费。
- **账本与消息补写**：子任务按 `(role, call_id)` 持久化，并行探索按原调用顺序提交父消息；若在工具账本落库后、父消息写入前崩溃，恢复时自动幂等补齐父消息。

### 2. 可治理的工作区工程记忆与异步反思

- **工作区隔离与角色可见性**：记忆按 `workspace_id`（及可选 `session_id`）落库于 `workspace_memories` 表，运行模式支持 `legacy`（默认兼容旧文件后端）、`off`、`readonly` 与 `readwrite`。不同角色仅可见对应类型的活跃记忆：
  - `Coder` / `Planner`：`preference`、`repo_fact`、`episodic_fix`、`reference`
  - `Explorer`：`repo_fact`、`reference`
  - `Reviewer`：`review_rule`（注入时提示独立复核，不直接静默压制问题）
- **源码新鲜度自动校验**：记忆关联的仓库路径在写入时记录文件 SHA-256 哈希；每次召回或查看时实时比对当前工作区源码，若文件发生变动或已删除，自动降级为 `stale_hint` 并标注过期路径；已拒绝或归档条目不再进入上下文。
- **分层检索与工具**：支持中英文双字、CamelCase 拆分及路径分词检索（旧版文件后端 `MemoryStore` 亦同步加固了 `fcntl` 文件锁与原子替换写入）；上下文自动注入已确认规则与高相关候选，并暴露 `search_memory`、`get_memory` 及（`develop` + `readwrite` 下需审批的）`propose_memory` 工具。
- **旧记忆导入与人工治理**：支持对原有目录记忆执行预览与幂等导入（`POST /api/workspaces/{workspace_id}/memories/import?preview=true|false`），并可在 Web 运行台侧边栏或 CLI 中对记忆执行**确认（`confirm`）**、**拒绝（`reject`）**与**归档（`archive`）**。
- **异步反思沉淀**：开启 `REVIEW_AGENT_MEMORY_REFLECTION_ENABLED=true` 且处于 `readwrite` 模式时，Run 在提交终态（`succeeded` 或含修复记录的 `failed`）的同一事务中冻结当前验收结论、改动文件哈希、失败历史与补丁引用，登记唯一反思意图。Celery Beat 每 15 秒扫描并由 Worker 异步提取最多 3 条可复用工程经验；其中通过验收且含修复证据的 `episodic_fix` 标记为 `verified_by_acceptance`，其余进入未验证候选池，且反思异常不影响既有代码交付。

---

## 任务模式与安全边界

### 三种冻结任务模式

任务创建时锁定 `task_mode`，运行期间不可越权切换：

| 模式 | 适用场景 | 权限与交付物 |
| :--- | :--- | :--- |
| **开发 `develop`**（默认） | Bug 修复、新功能实现、同会话增量迭代 | 在独立副本修改代码、容器内执行验收、按需委派 Explorer / Planner / Reviewer，最终生成 `delivery.patch`（不自动合并回原仓） |
| **只审查 `review`** | 审查原仓未提交改动（`workspace_changes`）或指定路径（`paths`） | 严格只读工具集，输出带文件/行号证据、已读范围与未覆盖项的结构化审查报告，不改代码、不跑项目脚本 |
| **只规划 `plan`** | 梳理复杂代码库实现、拆解改动方案与拟议测试 | 严格只读工具集（可结合 `--planner`），输出涉及文件、实施步骤、拟执行验证命令与不确定项清单 |

### 执行隔离边界说明

- **默认任务容器隔离（推荐）**：本机运行 API / Celery Worker 时默认启用 `docker` 执行后端（需预先构建 `Dockerfile.task`），工具命令与验收均在断网、非 root、只读根文件系统的受限容器中执行。
- **受限联网策略**：默认完全关闭；仅在显式配置 `REVIEW_AGENT_WEB_SEARCH_ENABLED=true`、API Key 及 `REVIEW_AGENT_WEB_SEARCH_PACKAGES` 白名单时，允许 `Planner` 查询白名单内的公开包与 API 文档（过滤疑似密钥前缀、限制调用配额、仅保留 HTTPS 结果并作为不可信外部参考传递），离线评测自动禁用。
- **Compose 一键体验说明**：`compose.yaml` 一键 Demo 容器内未嵌套挂载宿主机 Docker Socket，其内置 worker 以 `host` 模式在应用容器内运行自带可信示例，仅用于快速体验 Web/CLI 交互流程，不等同于独立任务容器沙箱隔离。

---

## 评测基准与实验体系

评测语料库（[`eval/manifests/formal.json`](eval/manifests/formal.json)）包含 **32 道冻结任务**（L1 简单 10 题、L2 中等 12 题、L3 困难 10 题），由 **16 道 `Starlette` / `FastAPI` / `SQLModel` 官方仓库真实历史 Issue/PR**、12 道保留题及 4 道跨层原子性/批处理定制题组成。

每道题均在同一断网评测镜像中通过预检（`eval-preflight`）：验证初始快照在可见测试与独立隐藏验收下均失败、参考补丁两项均通过、存量回归检查均通过。**`Pass@1` 主指标要求**：单次运行状态为 `succeeded`、产出的 `delivery.patch` 在干净初始快照上 `git apply` 成功、修改路径不越界，且通过容器内的独立隐藏验收脚本。

### 1. Harness 三组消融对照（已完成：32 题 × 3 组 = 96 次真实模型运行）

模型统一使用官方 `deepseek-flash`（原生工具调用协议），固定容器镜像摘要、上下文预算与任务快照（注：该轮消融未开启新增的 Explorer / Planner / 跨任务记忆开关）：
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

### 2. 多轮失败续修的上下文压缩实测（已完成）

在 6 道冻结任务的受控续修实验中，开关两侧先注入完全相同的 3 轮失败验收与完整 `pytest` 报错日志，再交由 `deepseek-flash` 独立完成后续修复与补丁交付：
- 压缩开启/关闭两侧均 **6/6（共 12/12）** 成功交付并通过独立隐藏验收；
- 开启上下文折叠摘要与长输出裁剪后，**首个续修请求的真实输入 Token 均值由 6,107 降至 4,154（降低 32.0%）**，无模型回放的序列化请求字节数降低 **33.9%**（22,856 → 15,119 bytes）。
- **实验记录**：[真实模型续修记录](docs/validation/context-repair-real-20261126.json) · [确定性回放记录](docs/validation/context-repair-replay-20261125.json) · [自然长任务配对记录](docs/validation/eval-context-20261125.json)

### 3. 多专家协作与跨任务记忆配对评测框架（已接入代码，待真实模型验证）

为避免将预算增加误归因于角色分工，`eval-matrix` 新增了两类受控配对实验设计（目前已完成代码接入与单元测试，待在干净评测环境中执行真实模型对比）：
- **Explorer 对照矩阵（`--design explorer`）**：固定 `full`（原基线）、`full-expanded`（同总调用硬顶但不启用 Explorer）与 `full-explorer`（同总调用硬顶并启用 Explorer）三组，支持 `--task <task-id>` 定向诊断原 `full` 步数耗尽题，或全量 32 题配对对比：
  ```bash
  uv run review-agent eval-matrix --design explorer --manifest eval/manifests/formal.json --out <output-dir>
  ```
- **跨任务记忆配对（`--design memory`）**：选取来自同一冻结上游仓库的两道任务，按 manifest 顺序对比 `memory-off` 与 `memory-on`（先执行任务一并完成反思落库，再在隔离命名空间下执行任务二）：
  ```bash
  uv run review-agent eval-matrix --design memory --manifest eval/manifests/formal.json \
    --task <task-1> --task <task-2> --out <output-dir>
  ```

---

## 可观测性与故障诊断（Langfuse）

开启 `REVIEW_AGENT_TRACING_ENABLED=true` 后，每次执行尝试会在本地生成仅含结构化元数据的 Trace（不泄露源码正文与密钥），涵盖主图执行、`subagent.explorer` / `subagent.planner` 子任务耗时与错误码，以及 `memory.suggested` / `memory.read` 召回事件，并可通过 `uv run review-agent trace <RUN_ID> --langfuse` 经 OTLP/HTTP 推送至自托管或云端 Langfuse。

![Langfuse 修复时间线](docs/demos/langfuse-repair.png)

上图展示了自托管 Langfuse 接收的一次完整闭环 Trace：首次 `pytest` 验收失败 → 触发 `verification.repair` → 应用修复补丁 → 二次验收通过 → 登记 `delivery.register` 产物。系统同时提供覆盖**同版本重复调用耗尽步数、工具参数校验失败、容器命令超时**三类典型异常的一键复现实验，详见 [可观测性文档](docs/observability.md)。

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
cp .env.example .env          # 配置 DEEPSEEK_API_KEY 及可选编排/记忆参数
docker build -f Dockerfile.task -t review-agent-task:dev .
docker compose up -d postgres redis

# 应用全部数据库迁移（含 0006_run_orchestration 与 0007_workspace_memory）
REVIEW_AGENT_DATABASE_URL=postgresql+psycopg://review_agent:review_agent@127.0.0.1:5432/review_agent \
  uv run alembic upgrade head

# 启动 API、Celery Worker（以及开启异步反思时的 Celery Beat），随后访问 http://127.0.0.1:8000/ 或使用 CLI：
export REVIEW_AGENT_API_URL=http://127.0.0.1:8000
uv run review-agent agent --workspace <registered-workspace-id>
uv run review-agent agent --workspace <registered-workspace-id> --mode plan --planner always
uv run review-agent agent --workspace <registered-workspace-id> --mode review --review-path app.py --review-focus "接口与权限边界"
```

完整的本地仓库登记、Checkpoint 初始化、任务取消与故障核对指南请参考 [部署与运维手册](docs/deploy.md)。

### 4. 启用多专家协作与工作区工程记忆

在 Web 运行台提交任务前，可展开输入框上方的「**协作与记忆**」面板单次选配 Explorer、Planner 与记忆模式，并在侧边栏点击「**工作区记忆**」查看来源与执行确认/归档，或在任务详情中展开「**专家子任务**」查看引用证据与模型消耗。

使用 CLI 时可通过参数与交互命令控制：

```bash
# 开启 Explorer 定位与工作区可写记忆
uv run review-agent agent --workspace <workspace-id> --explorer --planner on_demand --memory-mode readwrite

# 交互式 Shell 内常用新增命令：
#   /subtasks                                      查看当前/最近 Run 的 Explorer 与 Planner 报告及消耗
#   /memory list                                   列出当前工作区服务端记忆
#   /memory show <memory-id>                       查看单条记忆详情与来源证据
#   /memory confirm|reject|archive <memory-id>     确认、拒绝或归档工作区记忆
```

**旧文件记忆导入与异步反思启用**：
1. 先执行 `POST /api/workspaces/<workspace-id>/memories/import?preview=true` 预览待导入条目、冲突与无法解析文件，核对无误后以 `preview=false` 正式导入。
2. 如需在任务终态自动提取可复用经验，在 API、Celery Worker 与 Celery Beat 使用一致配置并设置 `REVIEW_AGENT_MEMORY_REFLECTION_ENABLED=true`，同时以 `--memory-mode readwrite`（或 `REVIEW_AGENT_MEMORY_MODE=readwrite`）运行任务。

<details>
<summary>编排与工程记忆相关环境变量一览（详见 .env.example）</summary>

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `REVIEW_AGENT_EXPLORER_ENABLED` | `false` | 是否默认在 `develop` 模式下启用 `Explorer` |
| `REVIEW_AGENT_EXPLORER_MAX_STEPS` | `4` | 单次 Explorer 子任务最大模型轮次（1–12） |
| `REVIEW_AGENT_PARALLEL_EXPLORERS` | `1` | 相邻 `delegate_explore` 最大并发数（1–4） |
| `REVIEW_AGENT_PLANNER_MODE` | `off` | Planner 默认模式：`off` / `on_demand` / `auto` / `always` |
| `REVIEW_AGENT_PLANNER_MAX_STEPS` | `4` | 单次 Planner 子任务最大模型轮次（1–12） |
| `REVIEW_AGENT_TOTAL_MODEL_CALLS` | 未设（开启专家时为 `2 * max_steps`） | 单次 Run 所有角色共享的模型调用硬顶 |
| `REVIEW_AGENT_MEMORY_MODE` | `legacy` | 记忆后端模式：`legacy` / `off` / `readonly` / `readwrite` |
| `REVIEW_AGENT_MEMORY_REFLECTION_ENABLED` | `false` | 是否在 `readwrite` 终态登记异步反思任务（需运行 Celery Beat + Worker） |
| `REVIEW_AGENT_WEB_SEARCH_ENABLED` | `false` | 是否允许 Planner 查询公开包文档 |
| `REVIEW_AGENT_WEB_SEARCH_API_KEY` | 空 | 公开文档搜索 API Key（Tavily） |
| `REVIEW_AGENT_WEB_SEARCH_PACKAGES` | 空 | 允许查询的公开包名白名单（逗号分隔，如 `fastapi,pytest`） |
| `REVIEW_AGENT_WEB_SEARCH_MAX_CALLS` | `3` | 单次 Run 公开文档搜索最大调用次数（1–8） |

</details>

---

## 核心 API 概览

| 接口 | 说明 |
| :--- | :--- |
| `POST /api/sessions/{session_id}/runs` | 创建 Run（支持冻结 `task_mode`、`reviewer`、`explorer`、`planner`、`memory_mode` 等参数） |
| `GET /api/runs/{run_id}/events` | SSE 实时事件流（支持 `Last-Event-ID` 断线续读） |
| `GET /api/runs/{run_id}/subtasks` | 获取该 Run 下 Explorer / Planner 子任务状态、证据、报告与模型调用数 |
| `GET / POST /api/workspaces/{workspace_id}/memories` | 检索工作区工程记忆（实时做文件哈希校验）或人工新增已确认记忆 |
| `POST /api/workspaces/{workspace_id}/memories/import` | 预览（`preview=true`）或导入（`preview=false`）旧文件后端记忆 |
| `GET / PATCH /api/workspaces/{workspace_id}/memories/{memory_id}` | 读取单条记忆详情，或执行 `confirm` / `reject` / `archive` 治理动作 |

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
| [docs/multi-agent-memory-plan-v2.md](docs/multi-agent-memory-plan-v2.md) | 多专家协作（Explorer / Planner / Web）、工作区工程记忆与异步反思方案及启用指南 |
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
