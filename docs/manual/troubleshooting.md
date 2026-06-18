# Troubleshooting

Use this page when a run fails or behaves unexpectedly.

## Common problems

| Problem | Likely cause | What to do |
| --- | --- | --- |
| `FileNotFoundError: agent-bus` or `No such file or directory` during startup | `agent-bus` is not on `PATH`. | Install AgentBus (`pipx install agent-bus` or `uv tool install agent-bus`) and ensure its bin directory is on `PATH` before invoking `runner`. |
| `BusUnavailable: agent-bus socket did not appear` | The `agent-bus serve` subprocess failed to start or the socket took more than 10 s to appear. | Check `{run_dir}/bus/server.log` for startup errors. Common causes: another process holds the socket, workspace not writable. |
| `TimeoutError: agents did not report ready: ['reviewer']` | One or more agents did not emit `AGENT_READY` within `defaults.agent_ready_timeout_seconds`. | Check `agents/{name}/stderr.log` and `agents/{name}/stdout.log`. The agent may have crashed, rejected the bootstrap prompt, or timed out itself. Increase `agent_ready_timeout_seconds` if the model startup is slow. |
| `RuntimeError: agents exited before ready: ['reviewer']` | An agent process exited before emitting `AGENT_READY`. | Check `agents/{name}/stderr.log` for the exit reason. Common causes: bad `command` path, missing executable, or environment misconfiguration. |
| `RuntimeError: stage {id} failed: timeout after {N}s` | The stage did not satisfy all completion criteria within `timeout_seconds`. | Check which criteria were not met. Run `cat bus/storage/*.jsonl` to see which events arrived — including `PROGRESS` events, which show whether the agent was still advancing or went silent. Check whether the required output files exist under `stages/{id}/outputs/`. Increase `timeout_seconds` or investigate agent behaviour. |
| `RuntimeError: stage {id} failed: agent {name} reported STAGE_FAILED` | An agent emitted `STAGE_FAILED`. | Check the `STAGE_FAILED` event body in the bus log (`bus/storage/*.jsonl`) and `agents/{name}/stdout.log` for the reason. |
| `RuntimeError: required artifact missing: {name}` | A file declared in `artifacts` with `required: true` was not produced. | Check whether the responsible agent wrote the file to `outputs_dir`. Verify the `path` in the artifact declaration matches where the agent wrote the file (both are relative to the run directory). |
| `WorkflowError: … schema validation failed` | The workflow YAML does not conform to the schema. | Run `runner validate workflow.yaml` for the exact field path and error message. Fix the field and re-validate. |
| `WorkflowError: missing required input: {name}` | A required input has no value and no default. | Supply the value in `--input inputs.yaml` or add a `default` to the workflow YAML. |
| `WorkflowError: duplicate agent names` or `duplicate stage id` | Two agents or stages share the same `name`/`id`. | Ensure every `agents[].name` and `stages[].id` is unique within the workflow. |
| `FAILED: a human approver requires --interactive` | A task-based workflow declares `human` in a producer's `approvals` but the run is non-interactive. | Add `--interactive` to the command, or set `interactive: true` in the inputs file. If running in CI or piped output, remove `human` from the approvals list. |
| Stage completion criterion never satisfied — source filter | An agent emitted `STAGE_COMPLETE` but the criterion requires a different source. | Check that the agent's `AGENTIC_AGENT_NAME` matches the `source` listed in the event criterion. The agent must use `--source "$AGENTIC_AGENT_NAME"` when emitting. |
| Stage instruction file not found | `instructions.{agent}` references a path that does not resolve relative to `workflow.yaml`. | Verify the path exists. Paths in `instructions` are resolved relative to the directory containing `workflow.yaml`. |

## Diagnosing a run

```bash
# 1. Check overall outcome
cat {run_dir}/summary.md

# 2. Find which stage failed
for f in {run_dir}/stages/*/status.json; do
  python -m json.tool "$f"
done

# 3. Check bus events in order
cat {run_dir}/bus/storage/*.jsonl | python -m json.tool | less

# 4. Check a specific agent's output
cat {run_dir}/agents/{name}/stdout.log
cat {run_dir}/agents/{name}/stderr.log

# 5. Check what instruction the agent received
cat {run_dir}/stages/{stage-id}/instructions/{agent-name}.md

# 6. Check what files the agent produced
ls -la {run_dir}/stages/{stage-id}/outputs/
```

## Telling slow progress from a silent failure

When a stage is taking a long time, `PROGRESS` events tell you whether the responsible agent is still working or has gone silent. Agents emit `PROGRESS` broadcasts at natural checkpoints during long tasks (each event carries `metadata.task` and `metadata.progress`). The runner logs them at INFO level and, in interactive mode, shows them in the live event feed.

```bash
# Show the PROGRESS events for a run, newest last
grep '"type": "PROGRESS"' {run_dir}/bus/storage/*.jsonl | python -m json.tool
```

- **Recent `PROGRESS` events** with an advancing indicator (`3 of 7`, then `5 of 7`): the agent is working; consider raising `timeout_seconds`.
- **No `PROGRESS` for a long time** before the timeout: the agent may be stuck or have crashed. Check `agents/{name}/stdout.log` and `stderr.log`.

## Resuming a run that failed partway through

When a run fails after one or more stages already succeeded, you do not have to
start over. Re-issue the original command against the same `--run-dir` with
`--resume`:

```bash
runner run workflow.yaml --input inputs.yaml --run-dir ./run --resume
```

The runner skips every stage whose `stages/<id>/status.json` reports `ok: true`
and continues from the first stage that did not complete. Before resuming:

1. Confirm which stage failed: `cat {run_dir}/summary.md`.
2. Fix the cause (raise a stage `timeout_seconds`, correct a model/API key, etc.).
3. Resume. The first incomplete stage is re-run in full — its agents redo their
   work from the prior stages' outputs. Stages already marked `ok` are not
   repeated.

Pass the same `WORKFLOW_PATH` and `--input` you used originally; resume resolves
stage prompt files relative to the workflow file, not the audit copy in the run
directory. Each resume attempt records a new `run_id` and a new
`bus/storage/<scope>.jsonl`, leaving the failed attempt's event log intact.

## Bus server did not start

Check `{run_dir}/bus/server.log` first:

```bash
cat {run_dir}/bus/server.log
```

If the log is empty, the server exited immediately. Verify:
1. `agent-bus version` works in the same shell.
2. The run directory is writable.
3. No stale `bus.sock` from a previous run occupies the same path. The `agent-bus` server removes stale sockets on startup, but a leftover socket from a crashed run that still has a process holding it open will block startup.

## Bootstrap prompt issues

The rendered bootstrap prompt is written to `agents/{name}/bootstrap.md` even in dry-run mode. Check it if an agent behaves unexpectedly:

1. All 8 substitutions (`{agent_name}`, `{agent_role}`, `{workflow_name}`, `{run_id}`, `{scope}`, `{bus_socket}`, `{events_log}`, `{permission}`) should have their literal placeholder text replaced.
2. If `bootstrap_prompt_file` is set, the extra prompt should appear after the `---` separator.

## Model configuration

If the agent model is unreachable:

1. Check that `COPILOT_PROVIDER_BASE_URL` (or the custom `api_key_env` variable) is set in the environment where `runner` is invoked.
2. Check `agents/{name}/stderr.log` for authentication or network errors.
3. If `model.offline: true`, verify the model endpoint is accessible locally.

## Interactive mode

### "interactive mode requires a TTY on stdin and stdout"

`--interactive` (or `interactive: true` in the inputs) needs a real terminal for
keyboard input. The run aborts with this message when stdin or stdout is not a
TTY — for example when output is piped, redirected to a file, or run under CI.
Run in an interactive terminal, or drop interactive mode (omit `--interactive`
and leave `interactive` unset/false) for unattended runs.

### Interactive mode doesn't seem to time out

In interactive mode, the runner intentionally does not enforce the
`agent_ready_timeout_seconds` deadline or per-stage `timeout_seconds`. The human
operator supervises the run — a stage will keep waiting until the agent completes,
an agent explicitly reports failure, or the user quits. This is expected
behaviour.

If you need the run to fail after a certain duration, run non-interactively or
quit manually from the TUI.

### An agent appears dead in the agent view

The agent view shows a best-effort liveness snapshot. In interactive mode, a
dead or non-ready agent does **not** auto-fail the run. Check the agent's log
tail from the agent view (`Enter` on the selected agent) to see what happened.
You can:

1. Note the issue and continue — if the agent's work is not needed for subsequent
   stages, the run may still complete.
2. Quit the run (`q`), fix the root cause (e.g., model credentials, agent
   command path), and resume with `--resume`.

### A reply or compose message was not sent

If the bus is briefly unavailable when you send a reply, the TUI keeps your
draft and shows an error in the footer. Navigate back to the same message and
press `r` again to retry. For compose, unknown recipient names are rejected
before anything is sent; correct the names (or use `*` to broadcast) and retry.

Type `:cancel` on its own line at any point during reply or compose to discard
the draft without emitting an event.

### Switching between bus and agent views

Press `b` for bus view and `a` for agent view. The header line always shows
which view is active. If the keys don't seem to work, check that you are not
actively composing a message — while in the compose pane, `a` and `b` are typed
into the buffer (the compose guard ensures you don't accidentally leave compose
mode). Exit compose with `:cancel` first, then switch views.
