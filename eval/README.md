# Coding eval assets

Frozen sample trees, task manifests, and trusted hidden acceptance live here.

- `samples/` — self-contained example projects. The runner starts each attempt from a fresh Git snapshot.
- `manifests/dev.json` — 8 development tasks (4 fix / 3 feature / 1 contract).
- `manifests/heldout.json` — original reserved tasks retained for reproducibility.
- `manifests/pilot.json` — 6 development tasks, separate from the formal set.
- `manifests/formal.json` — 32 held-out tasks at three difficulty levels.
- `manifests/context.json` — 6 predefined L3 tasks from the formal set with a higher shared repair budget.
- `hidden/<task_id>/check.py` — independent acceptance. Never copy into an Agent workspace.
- `corpus/` — candidate-visible tests, independent hidden checks and local reference patches.
- `profiles/` — original V02 profiles retained with the historical results.
- `results/` — local JSONL output (gitignored).

## Frozen corpus and preflight

| Source | Tasks | Pin |
| --- | ---: | --- |
| Starlette, FastAPI, SQLModel | 16 | Upstream issue or PR, faulty commit, fix commit and exported paths |
| Retained local held-out scenarios | 12 | Input tree digest and local reference patch |
| Purpose-built scenarios | 4 | Input tree digest and local reference patch |

The set has 10 L1, 12 L2 and 10 L3 tasks. Each task has an editable scope. The fixed public test is materialized into the `test-loop` and `full` workspaces, while `baseline` receives the clean source snapshot without `coding_eval_visible.py`. The evaluator can run the private acceptance only after scoring the delivery. Public open-source fixes can be in model training data, so the source mix should be reported with the scores. Here, held-out means the scenarios are reserved from Agent prompting and tuning.

Build the task and corpus images, then preflight each manifest. Upstream snapshots are acquired by the host and cached under `REVIEW_AGENT_DATA_ROOT`. All tests run offline inside the task image.

```bash
docker build -f Dockerfile.task -t review-agent-task:dev .
docker build -f Dockerfile.eval -t review-agent-eval:dev .
export REVIEW_AGENT_TASK_IMAGE=review-agent-eval:dev
export REVIEW_AGENT_EXECUTOR_BACKEND=docker
uv run --extra dev review-agent eval-preflight --manifest eval/manifests/formal.json \
  --out eval/results/preflight-formal.json
```

Preflight checks that a collected visible test fails on the original snapshot and that independent hidden acceptance reproduces the failure. The reference passes both checks, and the regression checks pass on both versions. Preflight also verifies the frozen input hash. [Recorded preflight](../docs/validation/eval-corpus-20261125.json)

## Delivery evaluation

The harness comparison uses the same model profile, fixed image ID, task snapshot, budgets and context optimization in all three arms. It disables MCP and persistent memory, and rotates the starting arm across tasks.

| Variant | Frozen visible checks and repair | Skills and Reviewer |
| --- | --- | --- |
| `baseline` | off | off |
| `test-loop` | on | off |
| `full` | on | on |

The baseline can inspect and use the standard tools. Its automatic acceptance and repair loop is off. Baseline to test-loop estimates the effect of the automatic test loop. Test-loop to full estimates the combined effect of Skills and Reviewer.

`delivery_passed` requires a successful run, the registered patch replaying cleanly inside the allowed paths, and independent acceptance of that replay. Pass@1 uses one scored attempt per arm and task. A diagnostic that passes on an incomplete workspace is recorded separately in `hidden_target`.

### Real-model runs

Configure `DEEPSEEK_API_KEY` locally and point `REVIEW_AGENT_BUDGET_PATH` at the existing approved CNY ledger. Set `DEEPSEEK_MODEL=deepseek-flash` for the official endpoint, `REVIEW_AGENT_PRICE_CURRENCY=CNY`, and the ledger's verified prices in `REVIEW_AGENT_PRICE_INPUT_PER_1M`, `REVIEW_AGENT_PRICE_OUTPUT_PER_1M` and `REVIEW_AGENT_PRICE_AS_OF`. The command checks authorization before running and the model client reserves and settles each request with that ledger.

```bash
uv run --extra dev review-agent eval-matrix --manifest eval/manifests/pilot.json \
  --out eval/results/pilot
uv run --extra dev review-agent eval-matrix --manifest eval/manifests/formal.json \
  --out eval/results/formal
uv run --extra dev review-agent eval-matrix --design context --manifest eval/manifests/context.json \
  --out eval/results/context
```

The pilot covers two existing local development cases, two upstream fixes and two purpose-built scenarios. Inspect its traces and budget before starting the 96 formal attempts. Use one output directory per protocol. The CLI records the commit, image ID, model, task hashes and budgets in `protocol.json`. It appends scored attempts and trace summaries to `runs.jsonl`. A platform or provider interruption stops the matrix and goes to `interruptions.jsonl`. Reissue the same command after resolving it to continue with the outstanding attempts. Tag tuning changes and start a fresh output directory when the protocol changes.

The formal report includes Pass@1, mean tool calls, elapsed time, and estimated cost at the configured CNY price with known coverage, plus outcomes and per-difficulty metrics. Per-run trace summaries retain latency percentiles, tool errors and provider usage.

The context comparison keeps the test loop and both task budgets fixed for each pair. It compares the 4,000-character tool preview and repair folding with the control's longer bounded previews and unfolded repair history. Source snippet injection follows the existing optimization flag. Both arms retain full logs and enforce the request budget. The report shows known token coverage, delivery passes and how many pairs actually reached two repair rounds. Use the repair counts to qualify any multi-round savings claim.

## Recorded experiments

The November 28 formal harness matrix completed all 96 attempts (`baseline` 22/32 = 68.8%, `test-loop` 23/32 = 71.9%, `full` 27/32 = 84.4%; zero unrecovered `invalid_tool_arguments` failures after enabling bounded protocol retries, baseline isolated from `coding_eval_visible.py`, and L3 step budget set to 36). Earlier diagnostic runs from November 25–26 are retained alongside for full traceability. [Latest formal matrix](../docs/validation/eval-formal-20261128.json) · [Latest preflight](../docs/validation/eval-corpus-20261128.json) · [Prior formal matrix](../docs/validation/eval-formal-20261126.json) · [Pilot](../docs/validation/eval-pilot-20261125.json) · [Natural context comparison](../docs/validation/eval-context-20261125.json)

The frozen resume checkout passed preflight for all 32 tasks while loading the 66 scored attempts. Its first outstanding attempt was `up-fastapi-header-error-location` in the `test-loop` arm. The dry run stopped before invoking the model. [Resume audit](../docs/validation/eval-resume-20261125.json)

### Controlled repair-history replay

The replay drives six frozen local tasks through three failed acceptance checks per arm. Both arms start with the same broken snapshot, two scripted unsuccessful edits, and full pytest diagnostic logs from the offline task image. The report measures the serialized messages and tool definitions immediately after the third failure and verifies that the run preserves the recent repair and both earlier repair attempts.

```bash
uv run --extra dev python eval/scripts/context_repair_replay.py \
  --out eval/results/context-repair-replay.json
```

The default uses a scripted reference fix for the final delivery and makes zero model API calls. On the six-case replay the average first continuation request fell from 22,856 to 15,119 serialized message and tool bytes, and all 12 scripted deliveries passed. [Replay evidence](../docs/validation/context-repair-replay-20261125.json)

To measure provider input Token use and independent delivery in the continuation, use `--real-tail` with an approved ledger and a fresh output path. Only the continuation goes to DeepSeek, and the real tail does not receive the reference fix. The replay results are reported separately from the naturally occurring repairs in the formal and context matrices.

With DeepSeek Flash handling the continuation after three identical scripted failures in each case, all 12 deliveries passed. The mean first continuation input fell from 6,107 to 4,154 provider-reported tokens. Mean total continuation input fell from 38,355 to 35,819 tokens. The scored comparison starts after the three scripted failures. [Real continuation evidence](../docs/validation/context-repair-real-20261126.json)
