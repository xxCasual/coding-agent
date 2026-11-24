# Coding eval assets

Frozen sample trees, task manifests, and trusted hidden acceptance live here.

- `samples/` — three self-contained example projects. Runner copies a clean git snapshot per run.
- `manifests/dev.json` — 8 development tasks (4 fix / 3 feature / 1 contract).
- `manifests/heldout.json` — 24 reserved tasks (12 / 8 / 4). Do not use for prompt tuning.
- `hidden/<task_id>/check.py` — independent acceptance. Never copy into an Agent workspace.
- `profiles/` — original V02 profiles retained with the historical results.
- `results/` — local JSONL output (gitignored).

Do not read held-out hidden checks when authoring prompts. Formal model runs belong to M12.

## Delivery evaluation

Current variants keep the model, tool execution environment, MCP, and context settings fixed.

| Variant | Frozen visible checks and repair | Skills and Reviewer |
| --- | --- | --- |
| `baseline` | off | off |
| `test-loop` | on | off |
| `full` | on | on |

Each manifest defines `visible_checks` as a list of command argument lists. A task may override the manifest default. The evaluator uses each task's step and repair limits. The runner stores each variant's JSONL in a new output file and rejects existing files. Use a fresh output directory for another attempt.

```bash
uv run --extra dev review-agent eval --manifest eval/manifests/dev.json \
  --variant test-loop --task-id dev-fs-fix-quantity --out eval/results/dev-01
```

`delivery_passed` requires a successful run, a registered patch that applies to a clean snapshot, and independent acceptance of the replayed patch. `hidden_target` records where the check ran. A diagnostic check on the current workspace can pass after an interruption or bad delivery. Old JSONL predates `delivery_passed`; its raw artifact scores remain available.
