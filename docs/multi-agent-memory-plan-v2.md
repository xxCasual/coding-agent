# Coding Agent 多智能体协作与跨任务记忆改造方案 V2

**状态**　已接入代码，生产链路与真实模型评测待验证 · 2026-12-02  
**首个交付**　在现有 `full` 上增加可关闭的串行 `delegate_explore`。Coder 可以把一个代码定位问题交给 Explorer，拿到有文件和行号支撑的回答，再决定如何编辑。第一轮用现有失败任务验证这一委派是否值得额外的模型调用。

## 1. 项目基线与分期

正式评测在三个配置上分别跑了相同的 32 道题。下表为历史观察值，后续实验要在同一版代码上重跑对照组。

| 历史配置 | 通过 | 步数耗尽 | 验证失败 |
|---|---:|---:|---:|
| baseline | 22 | 7 | 3 |
| test-loop | 23 | 6 | 3 |
| full | 27 | 4 | 1 |

17 次步数耗尽是 96 次运行的合计。下面四道题是 `full` 的全部步数耗尽样本。先读其工具轨迹，再判断耗时集中在定位、重复读取、修改还是验收。失败代码本身不能证明 Explorer 能解决问题。[正式评测记录](validation/eval-formal-20261128.json)

| 诊断任务 | 原任务步数上限 |
|---|---:|
| up-starlette-background-after-body | 36 |
| up-fastapi-header-error-location | 24 |
| up-fastapi-router-handler-cache | 36 |
| up-sqlmodel-annotated-key-fields | 36 |

| 交付顺序 | 用户能做什么 | 进入下一步的依据 |
|---|---|---|
| A · 串行 Explorer | 在 develop Run 中委派一次只读定位，并查看证据与消耗 | 故障恢复与预算测试通过；四题有逐题轨迹，32 题有配对结果 |
| B · 并行探索与前置计划 | 同批探索独立问题，编辑前获得计划，需要时查外部文档 | 并发、Planner、Web 分别有开关和独立验证 |
| C · 可治理的工程记忆 | 导入旧记忆，按工作区检索，查看来源、确认或禁用 | 数据迁移可重复执行，跨工作区隔离和文件变化测试通过 |
| D · 异步反思 | 在后续 Run 复用已交付工作的经验，追溯证据 | 投递与消费可恢复，记忆配对实验有有效的先写后读记录 |

C 的文件存储修复可与 A 独立提交。B 的 Planner 与 C 没有硬依赖。D 依赖 C 的证据、检索与治理接口。各功能可单独发布，默认启用的决定留到对应实验完成后。

## 2. A · 串行 Explorer，先跑通一次完整委派

**调用契约。** Coder 发送 `delegate_explore(question, path_hints=[])`。示例问题是“响应正文发出以后，哪个对象负责执行后台任务？请给出调用处和最近的测试”。Explorer 拥有独立消息历史，只能使用现有的列目录、读文件、文本搜索、Git 状态／差异和 Python AST 摘要工具。工具注册和执行都校验角色白名单。只有 Coder 可以修改任务工作区、运行命令和处理审批；代码执行继续使用现有隔离沙箱。

**返回契约。** 报告包含 `answer`、`evidence[{path,start_line,end_line,summary}]`、`related_tests`、`unchecked`、`based_on_revision`。运行时填写 revision，按本次实际读取记录核对路径和行号。查不到定义时允许空证据并说明缺口。子代理逐轮原文留在子任务记录内，父会话只收有长度上限的报告。失败、超时、取消和预算耗尽分别产生可识别结果，父图沿用现有取消和交付规则。Reviewer 继续执行现有验收后的审查流程，沿用 `RunOut.review` 与 finding 处置契约。

**落库与恢复。** 对两种 TaskStore 实现相同语义。建议以 `(run_id, parent_call_id)` 唯一标识一次委派，保存角色、规范化参数摘要、输入 revision、状态、读取证据、结果和用量。相同 ID 与不同参数冲突时返回明确错误。首版仅在同一 Run 中恢复同一次委派；新的问题取得新的调用 ID。每个模型轮次另有稳定 ID，恢复可定位到最后一个已持久化响应。

| 崩溃或重试位置 | 恢复行为 |
|---|---|
| 模型请求发出前 | 复用同一轮次预占记录。只有能证明尚未出站的调用才可继续发送 |
| 请求可能已发出，响应尚未持久化 | 记为 unknown，保留已占额度。可从供应商核对时再补结果，否则给父图返回受限失败。显式重新委派使用新 ID 和剩余额度 |
| 子任务结果已提交，父工具账本未完成 | 从子任务重建 ToolResult，按原 call_id 补父账本 |
| 工具账本已完成，父消息或游标未提交 | 独立检查固定消息 ID `tool-result:{call_id}`，幂等补写并恢复顺序。已有账本结果也要走这一步 |

修改现有 `_persist_tool_result()` 提前返回的分支，采用原子写入或可重复的账本到消息补写。事件消费者按稳定逻辑事件标识去重。审批、取消或用户追加指令到达时，沿用主图现有的暂停、跳过剩余调用和消息配对规则。

**预算与配置。** 创建 Run 时分别保存规范化请求选项和解析后的有效配置。相同幂等键、相同请求重试时复用首次快照，即使服务默认值已经变化；同一键配不同显式选项沿用现有冲突响应。旧 Run 缺少快照时按旧版行为恢复。快照包含角色开关、模型配置标识、各角色步数上限、全 Run 模型调用上限、记忆与搜索策略，不保存密钥。

所有发起模型请求的角色都经同一预占入口。发送前在单笔事务内按稳定轮次 ID 检查余额、预占并记录状态；响应后仅结算一次。PG 用 Run 行锁和唯一约束，InMemory 用同一临界区。Coder、Explorer、Planner、Reviewer 和协议纠错调用均纳入总量。现有 `BudgetLedger` 继续执行资金预算；Run 次数上限和货币预算分别记录，缺失用量保持未知。旧评测组保留原有步数行为。新实验分别记录父图步数、Reviewer 步数、探索步数和实际出站次数，避免再以父图步数推算总成本。

**A 的验收。** 用假模型通过正常的 TaskService 创建和执行 Run，验证成功委派、证据越界、专家越权、重复调用、预算耗尽以及上表各个断点。硬顶只剩一次时，三个竞争者中只有一个获得出站许可。服务重启后沿用冻结配置。关闭 Explorer 时，旧工具清单、只读任务权限、审批顺序和 Reviewer 输出与对照相同。两种存储都要覆盖幂等和恢复契约。

## 3. B · 并行探索、编辑前规划与联网

1. **只开放 Explorer 的并行。** 在 A 的串行路径上，仅把相邻的多个 `delegate_explore` 组成并行批次，建议初始并发度 2。每个分支显式创建独立调用帧，隔离 call_id、revision、execution_meta 和 skill_events，进入执行前绑定，结束后还原。子任务完成即落自己的账本，父消息按申请顺序补齐。单分支失败也产生一个结果。批间检查取消／新指令，批内停止启动未派发工作并保留已完成结果。遇到其他工具即形成串行边界，尤其是会更新审查状态的 `submit_review_response`。验收覆盖慢分支乱序完成、分支失败、批中取消和崩溃后补消息。
2. **单独接入 Planner。** `off` 保留旧行为，`on_demand` 由主模型在编辑前或验收失败后调用，`always` 在首次决策前触发，`auto` 使用可记录原因的确定性条件。将 preflight 做成具有稳定调用 ID 的步骤。恢复先读已有计划；同一输入直接复用，需求变更或显式重规划创建新版本。纯 `plan` 模式映射回现有 `PlanResult`，保留快照校验；`review` 模式沿用审查权限。角色共享逻辑等 Explorer 和 Planner 都实现后再提取，先复用现有注册表、模型接口和证据工具。
3. **Run 内共享结果。** 黑板只保存当前计划、少量 Explorer 摘要及子任务引用。计划包含目标文件、步骤、验证命令、不确定项、外部引用与输入 revision；建议的验证命令仍由 Coder 走现有审批。Explorer 对每份引用记录读取时的文件哈希，后续展示时标记已修改或删除的证据。更新计划时保留上一个版本引用，便于恢复与解释。
4. **最后接 Web。** 初版只实现一个配置好的搜索 Provider 和一个假 Provider。默认关闭，仅联网策略许可的 Planner 可以访问固定宿主机端点。搜索针对公开的包名、版本和 API 符号；查询与域名参数均做校验，拒绝源码片段、凭据、内部路径或超限输入。结果按长度和条数裁剪，保留来源，作为外部参考数据传递；其内容不能授予工具权限或改变验收条件。搜索前另行原子预占配额，持久化已发送状态和结果。只有已完成的结果可以回放，发送状态未知时沿用 A 的保守策略。离线评测不注册该工具，联网实验另行记录 Provider、时间和响应快照。

**分项验证。** 对同一批定位题分别比较串行和并行的耗时、token 及证据质量。比较 Planner 时固定 Explorer 和 Web 开关。再用确实需要外部文档的小样本比较离线 Planner 与联网 Planner，记录引用是否支撑结论。一次只改变要解释的功能。

## 4. C · 迁移旧数据，提供能验证来源的记忆

**先修现有文件后端。** 通过真实记忆目录中的条目 ID 定位文件，统一处理历史展示路径 `.memory/<文件>`、自定义目录和外置根目录。删除目标须是该目录下的实际条目。每次“查重、写入或压缩、重建索引”作为一次锁内操作；内部辅助方法共享同一锁，避免嵌套获取独立文件锁。条目与索引用临时文件后原子替换，索引可从条目重建。增加外置目录同名文件、并发去重、进程异常退出和中文／代码标识符检索测试。

**逐工作区导入。** 服务端以 `WorkspaceManager.memory_root_for(workspace_id)` 解析的可信目录为源。独立本地 CLI 的自选目录需显式指定。枚举条目、生成预览及无法解析清单，再以 `(workspace_id, source_entry_id)` 作导入唯一键，保存来源指纹。保留原 ID 映射、正文、标签、时间、确认状态和证据；历史哈希无法还原为“路径→哈希”时标记待复核。导入中断可续跑。导入后源文件与 DB 都发生编辑时报告冲突。逐条核对数量、正文与确认状态后切换读取；旧文件留存。切换后回退须先导出新增和修改条目并核验，防止丢失切换后的写入。

**数据与权限。** 首版实现 workspace 及其下的 session 作用域。每条记忆带归属、类型、状态、可信度、来源 Run／消息、关联文件及哈希、证据和版本。workspace、session、角色及类型过滤用于列表、搜索、按 ID 读取、更新和命中统计。用户级跨 workspace 偏好在具备稳定用户身份和授权模型后引入。`off` 关闭读写，`readonly` 只读且不产生候选、命中写入或反思任务，`readwrite` 允许有来源的候选。兼容旧配置 `REVIEW_AGENT_MEMORY_ENABLED=false`；升级时先维持已有后端和显式指令行为，迁移通过后按工作区切换。

| 类型 | 主要读者 | 采信规则 |
|---|---|---|
| preference | Coder、Planner；Reviewer 仅取审查相关项 | 用户确认后才可作为长期偏好 |
| repo_fact / reference | Coder、Planner、Explorer | 显示代码证据或文档来源，校验适用版本 |
| episodic_fix | Coder、Planner | 附失败证据、修复 revision 和通过的具体检查 |
| review_rule | Reviewer | `not_adopted` 产生带理由的候选，Reviewer 独立复核；抑制已知误报须有用户确认和明确适用范围 |

**检索与工具。** L0 只放已确认、当前角色适用的短规则；L1 结合需求、路径、失败证据预召回，建议初始最多 5 条；L2 由 `search_memory` 和 `get_memory` 按需取全文。`propose_memory` 是持久化写操作，按 call_id 去重，只能产生候选。首版共享中文双字、路径和代码标识符的分词与排序规则，PG 先按作用域过滤；通过中文、CamelCase、路径和无匹配样本验证两后端的召回，再决定是否增加索引扩展。

缓存只存候选 ID。查询键包含需求或追加消息版本、路径、失败证据和记忆版本；每次注入前重新检查状态及关联文件哈希，可按当前 revision 缓存校验结果。同一文件连续编辑、记忆被撤销或路径删除均会触发重新判定。过期条目标明变化并降为线索，已拒绝或归档的条目不进入上下文。

## 5. D · 让异步反思可追溯、可重试

在 Run 提交终态时，同一事务创建唯一的反思意图 `(run_id, reflection_version)`。成功交付且实际启用 readwrite 的 Run 可进入队列；失败但具有修复证据的 Run 只能产生未验证候选。输入证据冻结在对应 Run 的快照、验收与产物记录中。若交付物尚未登记，意图保持等待，由恢复流程补登记后再领取。哈希取自当次验收的源码，避免异步任务读取后续工作区状态。

生产环境扫描待处理意图并投递 Celery，发布失败保留待投递项，重复投递由消费者按唯一键领取。消费使用租约；模型请求复用 A 的出站规则和单独的反思预算。已提取的候选、证据及完成状态在同一事务落库；模型已返回且结果已持久化时，后续重试只做写入。模型调用成本归到源 Run 的反思项，报告中与交付成本分列。反思错误独立展示，已完成的代码交付仍可读取。

每次最多提取 3 条，允许 0 条。验证标签写明哪个检查在什么 revision 通过。相同来源和指纹幂等合并；模型发现冲突时保留候选与冲突关系，用户确认后再取代已确认规则。无数据库测试使用同一个 InMemoryTaskStore 显式驱动同一消费函数；生产链路用 PG、Redis 与独立 Worker 验证。验收覆盖终态提交后断电、Broker 不可用、重复消息、消费者中断和并发合并。

## 6. 代码入口与用户界面

下列路径以仓库根为基准。每阶段只扩展该阶段所需字段及迁移，保留旧 Run、旧 API 客户端和无外部服务的冒烟路径。

| 工程入口 | 拟修改内容 |
|---|---|
| `src/review_agent/harness/{coding_graph,tools,tool_params,runtime,context}.py` | 委派入口、结果补写、黑板、角色白名单、上下文与缓存 |
| `src/review_agent/harness/{reviewer,task_store,budget}.py`、`services/task_store_postgres.py`、`db/models.py`、`alembic/versions/` | 复用资金账本；扩展 Run 配置、轮次预占、子任务记录、记忆和反思意图；PG 和内存实现共用契约测试 |
| `src/review_agent/harness/memory/`、`services/workspace_manager.py` | 文件后端修复、导入、作用域与检索、证据校验 |
| `src/review_agent/services/{task_service,recovery,run_attempt,dispatch}.py`、`worker/tasks.py` | 请求幂等、断点恢复、终态意图与补发 |
| `src/review_agent/api/{routes,schemas}.py`、`clients/task_api.py`、`cli.py`、`frontend/` | 在创建 Run 时选择功能；查看子任务、用量与证据；按工作区列出、确认、拒绝、归档记忆 |
| `src/review_agent/eval/{models,runner,matrix}.py`、`tests/`、`scripts/fullstack-smoke.py` | 配置解析、配对评测、恢复测试、独立 Worker 冒烟 |

先通过 `GET /api/runs/{run_id}/subtasks` 提供只读报告。B 增加 Planner 选项和计划展示；C 增加工作区记忆列表、详情及更新接口。在线 CLI 的 `/memory` 随当前注册 workspace 访问服务端，原本地命令保持可用并显示所用目录。前端复用现有运行事件和审查面板，展示子任务的角色、输入版本、证据、状态与用量；已有客户端继续读取 `RunOut.review`。API 对配置快照、冲突响应和资源归属做集成测试。

## 7. 实验与发布判据

为评测组引入显式能力配置，或在现有 `full` 基础上施加覆盖。当前 `apply_variant()` 和 `reviewer_for()` 都通过名字等于 `full` 判断，直接传一个新名字会关闭 Skills 与 Reviewer。旧组冻结原工具清单、提示模板、步数语义、模型配置、上下文优化及沙箱配置。所有标准组显式关闭新增角色、Web 与跨任务读写；仅实验组开放正在测量的能力。将解析后的配置写进评测协议。

| Explorer 实验组 | 配置与解释 |
|---|---|
| A0 原 full | 原父图与 Reviewer 预算。重跑用于确认历史基线可比性 |
| A1 full 扩预算 | 原 Coder + Reviewer，无 Explorer。与 A2 使用相同的全 Run 调用硬顶、模型、资金限制及 Reviewer 配额，允许 Coder 使用剩余额度 |
| A2 full + Explorer | 沿用 A1 的总量与父图上限；Coder 可将其中部分额度用于 Explorer。记录未用额度和各角色实际消耗 |

每道题从其原预算派生 A1/A2 的相同硬顶，可在首次实验预先固定为原 max_steps 的 2 倍。允许 A1 用完总量，避免旧父图上限提前截断预算对照。A2 中每次委派由已经发生的父模型轮次发出，子模型每次真实调用再独立计数。先跑四题检查工具轨迹，再用完整 32 题比较各组。记录 Pass@1、逐题得失、步数耗尽、实际模型调用、输入／输出 token、费用和端到端耗时。给出原 27 个通过任务的回退清单。模型未返回 usage 时单列覆盖率。

**决定是否默认开启。** 若 A2 仅超过 A0，尚不能把收益归给角色分工。若 A2 相对 A1 多解题，或在相同交付结果下明显节省费用或耗时，再结合逐题证据决定默认策略。四题是已知失败样本，只作诊断。完整实验结果模糊时保留按需开关，并记录成本与回退任务。

**记忆实验单独运行。** 每对任务固定同源仓库、题序和初始化版本。处理组先执行任务一，等反思完成并记录条目 ID，再执行任务二；对照组以相同条件执行任务一和任务二，第二题关闭记忆读取。组内共享记忆命名空间，组间及题对间隔离，任务源码每次从规定快照初始化。当前 runner 为每次尝试创建新 workspace_id 和 InMemoryTaskStore，需要为这项设计显式注入共享记忆上下文。反思只读当次公开交付证据，隐藏测试与评分结果不进入记忆。记录命中、采用、过期降级、误导、第二题结果，以及两题合计成本。

**第一步即可领取的任务。** 从 `tests/test_eval_runner.py`、`tests/test_recovery.py` 和 `tests/test_local_reviewer.py` 入手，先固定旧 full 的有效工具与 Reviewer 设置，以及“账本有结果、父消息缺失”的恢复预期。随后用一个假 Explorer 从 TaskService 跑通 A，再接真实模型完成四题诊断。B、C、D 各有独立的完成条件，可分别交给后续开发窗口。

## 8. 启用与验证

部署前用 `alembic upgrade head` 应用 `0006_run_orchestration` 与 `0007_workspace_memory`。子任务、调用预占与反思意图存于 Run 的编排账本。工程记忆按工作区保存在独立表。默认维持原有运行行为，旧记忆仍用文件后端，Explorer、Planner、联网及反思由设置或请求显式启用。

- 试用串行 Explorer：`review-agent agent --workspace <workspace-id> --explorer`。完成一轮后，输入 `/subtasks` 读报告。
- 试用只读规划：`review-agent agent --workspace <workspace-id> --mode plan --planner always`。
- 服务端工作区记忆导入：先 POST `/api/workspaces/<workspace-id>/memories/import?preview=true` 检查导入项、冲突与无法解析项，再用 `preview=false` 导入。确认后用 CLI 的 `--memory-mode readonly` 或 `--memory-mode readwrite` 运行新任务。通过 `/memory list`、`/memory show <id>` 和 `/memory confirm <id>` 查看及治理服务端记录。
- 部署异步反思：在 API 与 Worker 使用一致的配置，启用 `REVIEW_AGENT_MEMORY_REFLECTION_ENABLED=true`，运行 Redis、Celery Worker 与 Beat。只有有效模式为 `readwrite` 的合格 Run 会登记反思意图。
- 执行 Explorer 配对评测：在 Docker 和预算账本可用的干净 checkout 中运行 `review-agent eval-matrix --design explorer --manifest eval/manifests/formal.json --out <output>`。四题诊断可重复传入 `--task <task-id>`。完整评测使用新的输出目录并省略过滤参数。
- 执行记忆配对评测：用 `--design memory` 和两个来自同一冻结上游源码的 `--task` 参数。顺序由 manifest 决定。处理组必须先完成写入后才运行第二题。
