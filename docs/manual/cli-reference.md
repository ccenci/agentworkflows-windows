# CLI reference

The runner exposes two commands: `run` and `validate`.

## `runner run`

Execute a workflow.

```
runner run WORKFLOW_PATH [OPTIONS]
```

| Argument / Option | Required | Default | Description |
| --- | --- | --- | --- |
| `WORKFLOW_PATH` | yes | — | Path to the workflow YAML file. |
| `--input`, `-i` | no | none | Path to a YAML file supplying runtime input values. |
| `--run-dir`, `-r` | no | `./run` | Directory for all run output. Created if it does not exist. |
| `--dry-run` | no | `false` | Validate, normalise inputs, and render bootstrap prompts without starting the bus or agents. |
| `--log-level` | no | `info` | Runner log verbosity: `debug`, `info`, `warning`, `error`. |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Workflow completed successfully. All required artifacts are present. |
| `1` | Workflow failed: stage failure, timeout, agent crash, missing artifact, or workflow YAML error. |

On exit `0`, the runner prints:

```text
OK: run <run_id>
```

On exit `1`, the runner prints the failure reason to stderr:

```text
FAILED: RuntimeError: stage fetch-and-review failed: timeout after 300s
```

### Dry-run mode

`--dry-run` resolves the workflow, normalises inputs, renders every agent's bootstrap prompt to disk, and logs what would happen — then exits without starting the bus or spawning any agents. Use it to verify:

- The workflow YAML is valid.
- All required inputs are present.
- All `bootstrap_prompt_file` paths resolve correctly.
- Prompt rendering substitutions produce the expected output (inspect `agents/{name}/bootstrap.md` in the run dir).

```bash
runner run workflow.yaml --input inputs.yaml --run-dir ./dry-run --dry-run
```

### Examples

```bash
# Minimal invocation
runner run workflow.yaml

# Specify inputs and run directory
runner run workflow.yaml --input inputs.yaml --run-dir /runs/pr-1234

# Dry run with debug logging
runner run workflow.yaml --input inputs.yaml --dry-run --log-level debug
```

## `runner validate`

Validate a workflow YAML against the schema.

```
runner validate WORKFLOW_PATH
```

| Argument | Required | Description |
| --- | --- | --- |
| `WORKFLOW_PATH` | yes | Path to the workflow YAML file. |

On success (exit `0`):

```text
OK: workflow=my-workflow agents=3 stages=2
```

On failure (exit `1`):

```text
INVALID: workflow.yaml: schema validation failed: 'required' is a required property
```

`validate` does not start the bus, spawn agents, or write any run output. Use it in CI to catch authoring errors before runtime.

## Environment variables

The runner does not read any environment variables of its own. Model-related variables (`COPILOT_PROVIDER_API_KEY`, etc.) are forwarded from the host environment to agent processes as described in `model.api_key_env`. See [Agent guide — environment variables](agent-guide.md#environment-variables).
