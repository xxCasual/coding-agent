# Coding run traces

Set `REVIEW_AGENT_TRACING_ENABLED=true` in the environment of the API and the worker. Each completed attempt stores a metadata-only trace in the configured data root under `traces/<run_id>/`. Attempts share a trace ID and appear under one run, including attempts made after an approval or worker restart.

```bash
uv run review-agent trace RUN_ID --out run-trace.json
uv run review-agent trace RUN_ID --langfuse
```

The first command keeps the JSON local. The second publishes the recorded spans to the configured Langfuse project via its OTLP/HTTP endpoint. Set `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` before publishing. For a self-hosted instance, use its base URL without an API path. The application records the coding session ID and mode. Set `REVIEW_AGENT_TRACE_USER_ID` for a pseudonymous user identifier.

The trace contains model turns, tool calls, workspace reconciliation, approval waits, verification commands, repair rounds and Reviewer execution. It records timings, version fingerprints, error codes and known token usage. Source code, prompts, output, arguments and workspace paths stay out of the trace. Configure `REVIEW_AGENT_PRICE_CURRENCY` when configuring model unit prices. A priced model call appears as Langfuse cost only when its configured unit price is in USD.

The summary includes elapsed time, active attempt time, approval wait, per-span duration percentiles, tool failure rate, and known token and estimated cost totals with their coverage. Tool approvals and cancellations sit outside the failure-rate denominator. Three equivalent tool calls on the same workspace version within an attempt flag a possible lack of progress. Paused calls retain their reference for approval correlation.

### Context and command evidence

The context assembly span records the estimated input, available budget, and omitted or shortened message count. Model spans record provider-reported usage when available. The estimate measures serialized request size and uses an approximation for tokens.

Long stdout and stderr remain available under the run's command artifacts. The model sees a preview with the beginning, tail, recognizable errors from throughout the log, and run-local references. It can call `read_run_log` with a reference and a line range. Older repair attempts carry the failed version, tracked edits, failure and log references in a compact record. The latest repair prompt stays in the conversation. The comparison control keeps observations up to 12,000 characters and disables repair folding and source snippets. Both settings enforce the overall request budget.

## Local Langfuse

The optional overlay runs the upstream development stack under a separate Compose project. It exposes the web UI on loopback, with PostgreSQL, Redis, ClickHouse and MinIO on the Compose network.

```bash
curl -fsSL https://raw.githubusercontent.com/langfuse/langfuse/973c985d543ae42533cbd2618aea6fdd0d2132b6/docker-compose.yml \
  -o /tmp/coding-langfuse-upstream.yaml
docker compose -p coding-langfuse -f /tmp/coding-langfuse-upstream.yaml -f compose.langfuse.yaml \
  up -d langfuse-web langfuse-worker
```

Before starting the stack, set the deployment secrets listed by the upstream guide, using a dedicated environment file with `--env-file` when needed. Use the web UI at `http://127.0.0.1:3000` to create a project and API keys. The default uses port 3000. If you set `CODING_LANGFUSE_PORT`, set `NEXTAUTH_URL` and `LANGFUSE_BASE_URL` to the same address. [Upstream Compose guide](https://langfuse.com/self-hosting/deployment/docker-compose)

## Reproduce a repair trace

```bash
uv run --extra dev python scripts/fake-model-smoke.py --trace-out /tmp/coding-repair.json
uv run --extra dev python scripts/fake-model-smoke.py --langfuse
```

The scripted demonstration first triggers a failing pytest check. The Agent enters the repair loop, applies its patch, runs the check again and publishes the resulting patch. On 2026-11-25, the self-hosted Langfuse API returned 21 observations for that run. [Timeline](demos/langfuse-repair.png) and [observations verified by the API](validation/langfuse-repair-20261125.json).

## Reproduce diagnostic signals

```bash
docker build -f Dockerfile.task -t review-agent-task:dev .
uv run --extra dev python scripts/fake-model-smoke.py \
  --diagnostics-out /tmp/coding-diagnostics.json --langfuse
```

The script uses the configured Docker task image for commands and a scripted model with unknown Token usage. Omit `--langfuse` to keep the output local.

| Scenario | Trace evidence | Where to look |
| --- | --- | --- |
| Repeated read | Four equivalent reads against the same workspace fingerprint, then `budget.step_limit` with `step_budget` | Compare the repeated tool calls and preceding model turns. The step limit ended the run. |
| Missing tool argument | `tool` records `invalid_arguments` | Check the tool schema and the local tool result for the required argument. |
| Docker command timeout | `tool` records `timed_out` with `timeout` | Check the command timeout and its stored log. The script completes on the next model turn. |

The self-hosted Langfuse API returned 19, 12 and 12 observations for these three runs respectively. The JSON includes latency, tool counts, failure signals and usage coverage for each run. [Diagnostic evidence](validation/langfuse-diagnostics-20261125.json)

Two real DeepSeek Flash runs were also uploaded to the self-hosted instance. The passing pilot delivery returned 32 observations. The context run that stopped on invalid model tool arguments returned 43. Both reports include provider Token usage and trace identifiers. [Real-model traces](validation/langfuse-deepseek-20261125.json)
