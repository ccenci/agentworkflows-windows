# Run directory layout

The runner writes everything for a single execution into a dedicated directory. Pass `--run-dir` to choose its location; the directory (and any missing parents) is created automatically.

## Top-level structure

```text
{run_dir}/
├── workflow.yaml                  # copy of the workflow YAML (audit)
├── inputs.yaml                    # copy of the supplied inputs file (audit)
├── inputs.normalized.json         # merged inputs after defaults (audit)
├── summary.json                   # machine-readable run summary
├── summary.md                     # human-readable run summary
├── inputs/                        # reserved for future use
├── prompts/                       # reserved for future use
├── bus/                           # AgentBus server state
├── agents/                        # one subdirectory per agent
├── stages/                        # one subdirectory per stage
└── artifacts/                     # reserved staging area for declared artifacts
```

## `bus/`

```text
bus/
├── bus.sock         # Unix domain socket used by the bus server and all clients
├── server.log       # combined stdout/stderr from the agent-bus serve process
└── storage/         # AgentBus JSONL event storage (one file per scope)
    └── {scope}.jsonl
```

The scope file name is `{workflow.name}.{run_id}.jsonl`. You can inspect it directly:

```bash
cat bus/storage/{scope}.jsonl
```

Each run — including each `--resume` attempt against the same run directory — uses
a fresh `run_id` and therefore writes a separate `{scope}.jsonl` file. Earlier
attempts' event logs are left in place so the full history is auditable.

## `agents/`

One subdirectory per declared agent:

```text
agents/
└── {agent-name}/
    ├── bootstrap.md   # rendered bootstrap prompt delivered to the agent via stdin
    ├── pid            # process ID of the agent subprocess (written at startup)
    ├── stdout.log     # agent stdout
    └── stderr.log     # agent stderr
```

`bootstrap.md` is the authoritative record of what was sent to the agent. Compare it with `stdout.log` to understand what the agent produced in response.

## `stages/`

One subdirectory per stage, created when the stage begins:

```text
stages/
└── {stage-id}/
    ├── status.json             # stage outcome: ok, reason, started_at, ended_at
    ├── instructions/
    │   └── {agent-name}.md    # rendered instruction prompt for each participating agent
    └── outputs/               # files written by agents during this stage
```

`status.json` shape:

```json
{
  "id": "fetch-and-review",
  "ok": true,
  "reason": "ok",
  "started_at": 1748986200.123,
  "ended_at": 1748986245.678
}
```

`instructions/{agent}.md` contains the final rendered prompt that was sent to each agent as the `STAGE_INSTRUCTION` event body. Useful for debugging unexpected agent behaviour.

`status.json` also drives `--resume`: when you re-run with `--resume` against the
same run directory, every stage whose `status.json` reports `ok: true` is skipped
and the run continues from the first stage that did not complete. See
[Resuming a halted run](cli-reference.md#resuming-a-halted-run).

Agents write output files under `outputs/`. File completion criteria (`completion.files`) reference paths relative to the run directory, so a file at `stages/review/outputs/findings.md` is declared as:

```yaml
completion:
  files:
    - path: stages/review/outputs/findings.md
```

## `artifacts/`

A reserved staging area. The runner checks declared artifact paths after all stages complete, but does not move or copy files there automatically — agents write directly to the paths they are told to use. Typically artifacts are files under `stages/{id}/outputs/` that are declared in the `artifacts` section with the full relative path.

## Key files explained

| File | Purpose |
| --- | --- |
| `inputs.normalized.json` | Merged result of all declared defaults and supplied values. Pass to the next run for reproducibility. |
| `summary.json` | Per-stage outcomes (ok, reason, duration), artifact presence, run_id, and overall ok/reason. |
| `summary.md` | Human-readable version of `summary.json` with a per-stage table and artifact checklist. |
| `bus/server.log` | Full `agent-bus serve` output. Check here first when the bus fails to start. |
| `agents/{name}/bootstrap.md` | Exact prompt delivered to the agent. |
| `stages/{id}/status.json` | Per-stage result including timestamps and failure reason. |

## Inspecting a completed run

```bash
# Was the run successful?
cat summary.md

# What did the bus receive?
cat bus/storage/*.jsonl | python -m json.tool | less

# What did reviewer produce in the first stage?
cat stages/fetch-and-review/outputs/findings.json

# What instruction was reviewer given?
cat stages/fetch-and-review/instructions/reviewer.md

# Why did the reviewer agent exit unexpectedly?
cat agents/reviewer/stderr.log
```
