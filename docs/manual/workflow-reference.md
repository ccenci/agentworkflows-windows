# Workflow YAML reference

A workflow is a YAML file that declares agents, stages, and the criteria that advance the run forward.

## Document envelope

```yaml
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: my-workflow         # required
  description: "..."        # optional
  version: "1.0.0"          # optional
```

| Field | Required | Notes |
| --- | --- | --- |
| `apiVersion` | yes | Must be exactly `agentic.ciena.com/v1`. |
| `kind` | yes | Must be exactly `Workflow`. |
| `metadata.name` | yes | Pattern `^[a-z0-9][a-z0-9._-]*$`, max 64 characters. Used as the AgentBus scope prefix (`{name}.{run_id}`). |
| `metadata.description` | no | Human-readable description. |
| `metadata.version` | no | Semver string for the workflow package. |

## `inputs`

Declare runtime parameters the workflow accepts.

```yaml
inputs:
  - name: pr_url
    description: "Bitbucket PR URL to review."
    required: true
  - name: max_findings
    description: "Maximum number of findings to report."
    required: false
    default: 20
```

| Field | Required | Notes |
| --- | --- | --- |
| `name` | yes | Pattern `^[a-zA-Z_][a-zA-Z0-9_]*$`. Passed to agents in `STAGE_INSTRUCTION` metadata. |
| `description` | no | Displayed in validation output. |
| `required` | no | Default `false`. Run fails at startup if a required input has no value and no default. |
| `default` | no | Any YAML value. Used when the input is absent from the inputs file. |

Inputs are merged: a value supplied in `--input` takes precedence over the declared `default`. The merged result is written to `inputs.normalized.json` for audit.

## `agents`

Declare every agent process the runner will spawn.

```yaml
agents:
  - name: reviewer
    role: "Code reviewer"
    permission: review_only
    model:
      name: gpt-4o
      provider_base_url: https://api.example.com/v1
      offline: false
      api_key_env: MY_API_KEY
    command: ["/usr/local/bin/my-agent"]
    bootstrap_prompt_file: prompts/reviewer-extra.md
    env:
      CUSTOM_VAR: "value"
```

| Field | Required | Notes |
| --- | --- | --- |
| `name` | yes | Pattern `^[a-z0-9][a-z0-9._-]*$`, max 64 characters. Must be unique within the workflow. Used as the AgentBus `source` and `dest` identity. |
| `role` | no | Free text passed to the agent's bootstrap prompt as `{agent_role}`. |
| `description` | no | Human-readable description of the agent's purpose. |
| `permission` | no | `review_only` (default) or `code_suggestion_allowed`. Sets the `AGENTIC_AGENT_PERMISSION` environment variable. |
| `model.name` | yes | Model identifier passed as `COPILOT_MODEL`. |
| `model.provider_base_url` | no | LLM gateway URL passed as `COPILOT_PROVIDER_BASE_URL`. |
| `model.offline` | no | Default `false`. If `true`, sets `COPILOT_OFFLINE=true`. Omitting this field does not set `COPILOT_OFFLINE`. |
| `model.api_key_env` | no | Default `COPILOT_PROVIDER_API_KEY`. If set to a different env var name, the runner reads that variable from the host environment and forwards it as `COPILOT_PROVIDER_API_KEY`. |
| `command` | no | Array of strings overriding the default agent executable (`/opt/agentic/llm-agent.sh`). |
| `bootstrap_prompt_file` | no | Path relative to `workflow.yaml` to an extra Markdown file appended after the standard bootstrap prompt. |
| `env` | no | Additional environment variables injected into the agent process. |

### Writing a workflow-specific bootstrap file

When `bootstrap_prompt_file` is set, the runner prepends the standard runner bootstrap (covering bus loop, event protocol, permissions, termination, and secret handling) and appends the workflow file after a `## Workflow-specific instructions` transition heading. The combined prompt looks like:

```
{runner bootstrap content}

---

## Workflow-specific instructions

{bootstrap_prompt_file content}
```

The workflow bootstrap file should contain **only** content that is unique to the workflow:

- **Ownership** — which directories or files this agent reads and writes.
- **Coordination protocols** — the stage-by-stage sequence of events this agent emits and waits for.
- **Output formats** — required document structure or schema for files the agent produces.
- **Workflow-specific constraints** — file-boundary rules specific to this workflow.

Do **not** repeat bus-loop instructions, secret-handling rules, or termination behaviour — the runner bootstrap already covers them. Duplicating runner-provided instructions is tolerated (for backward compatibility) but no longer recommended.

Minimal example:

```markdown
## Your ownership

You own `docs/designs/` (write) and `docs/requirements/` (read-only).
Never modify files outside `docs/designs/`.

## Stage protocol: design-and-testplan

1. Wait for `STAGE_INSTRUCTION` addressed to you.
2. Read `stages/requirements/outputs/requirements.md`.
3. Write `{outputs_dir}/design.md`.
4. Emit `REVIEW_REQUEST` directed to `human`, then block for `APPROVE`/`REJECT`.
5. On approval, emit `STAGE_COMPLETE` with `{"stage_id":"design-and-testplan","outputs":["design.md"]}`.
```

### Permission model

| Value | Meaning |
| --- | --- |
| `review_only` | Agent MUST NOT propose code changes, patches, or file edits. Produces findings and analysis only. |
| `code_suggestion_allowed` | Agent may produce code suggestions and file edits. |

The runner sets `AGENTIC_AGENT_PERMISSION` to the declared value. The agent process is expected to honour it.

## `stages`

Stages execute in declaration order. A stage can use the classic `agents`/`instructions`/`completion` model or the **task-based** (Ralph-loop) model via `tasks`.

### Classic stages

```yaml
stages:
  - id: review
    description: "Review the pull request."
    agents: [reviewer]
    instructions:
      reviewer: prompts/review.md
    timeout_seconds: 300
    completion:
      events:
        - type: STAGE_COMPLETE
          source: reviewer
      files:
        - path: stages/review/outputs/findings.md
          min_bytes: 10
```

| Field | Required | Notes |
| --- | --- | --- |
| `id` | yes | Pattern `^[a-z0-9][a-z0-9._-]*$`, max 64 characters. Must be unique within the workflow. |
| `description` | no | Included in the default instruction body when no `instructions` entry is provided for an agent. |
| `agents` | no* | List of agent names participating in the stage. If absent, the keys of `instructions` are used. At least one agent must be resolved. |
| `instructions` | no | Mapping of agent name → path (relative to `workflow.yaml`) to a prompt template file. Agents with no entry receive a default instruction derived from the stage description. |
| `timeout_seconds` | no | Overrides `defaults.stage_timeout_seconds`. Must be at least 1. |
| `completion.events` | no | List of event criteria (see below). |
| `completion.files` | no | List of file criteria (see below). |
| `tasks` | no | Task-based stages (Ralph-loop). If present, the runner uses the task orchestration model instead of classic `completion` criteria. |

If no `completion.events` are declared, the default completion criterion is: every participating agent must emit `STAGE_COMPLETE`.

### Task-based stages

When a stage declares `tasks`, the runner switches to the **Ralph-loop** orchestration model. The runner drives a producer agent through its definition of done, collects reviewer verdicts on each draft, and iterates until all reviewers approve.

A task-based stage must declare exactly one **producer** and at least one other task (reviewer or responder).

```yaml
stages:
  - id: implement
    description: "Implement the new feature."
    tasks:
      - agent: coder
        type: producer
        instructions: prompts/implement.md
        artifact: stages/implement/outputs/feature.md
        dod:
          - kind: file
            path: stages/implement/outputs/feature.md
            min_bytes: 50
        approvals: [reviewer]
      - agent: reviewer
        type: reviewer
        reviews: coder
        instructions: prompts/review.md
```

#### Task fields

Each entry in `tasks` declares one agent's role:

| Field | Required | Notes |
| --- | --- | --- |
| `agent` | yes | Name of the agent declared in `agents`. Must be unique within the stage's tasks. |
| `type` | yes | One of `producer`, `reviewer`, `responder`. Exactly one producer per stage. |
| `instructions` | no | Prompt template file (relative to `workflow.yaml`). |
| `artifact` | no* | Producer deliverable path (relative to run directory). Required for `type: producer`. |
| `dod` | no* | Producer definition of done: array of checks. Required for `type: producer`. See [DoD checks](#dod-checks). |
| `approvals` | no | List of approver identities. For `type: producer`. Each named approver must approve the draft before the stage completes. See [Human approver](#human-approver). |
| `allowed_paths` | no | Workspace path prefixes the producer may modify. Scope enforcement. |
| `reviews` | no* | For `type: reviewer`: name of the producer agent whose draft this agent reviews. Required for reviewer tasks. |
| `answers` | no | For `type: responder`: event types this agent answers. |

#### DoD checks

The producer's definition of done is an AND-set of deterministic checks. The runner evaluates all checks after each producer invocation; if any fail, the runner reprompts the producer with the failures until `defaults.reprompt_cap` is reached.

| Check `kind` | Description |
| --- | --- |
| `file` | File exists at `path` (relative to run directory). Optional `min_bytes`. |
| `contains` | File at `path` contains the specified `text`. |
| `command` | Runs `command` in the workspace; exit code 0 passes. |
| `diff` | Workspace git diff is restricted to `allowed_paths`. |
| `json_schema` | File at `path` validates against `schema`. |

#### Human approver

The special approver identity `human` lets a person review the producer's draft from the interactive console. When `human` appears in a producer's `approvals`, the runner:

- Emits `DRAFT_READY` to `human` (same as for agent reviewers) but does **not** spawn an agent process.
- Waits for a human `APPROVE` or `COMMENT` verdict from the interactive console, correlated by `in_reply_to` to the draft sequence.
- Treats the human verdict identically to an agent verdict: all-APPROVE closes the stage; any `COMMENT` triggers a producer re-draft.

```yaml
tasks:
  - agent: coder
    type: producer
    artifact: stages/implement/outputs/feature.md
    dod:
      - kind: file
        path: stages/implement/outputs/feature.md
        min_bytes: 50
    approvals: [reviewer, human]   # both must approve
```

**A `human` approver requires `--interactive`.** If the workflow declares a human approver but the run is non-interactive, the runner fails fast with:

```text
FAILED: a human approver requires --interactive; this workflow declares 'human' in a producer's approvals but the run is non-interactive
```

Workflow validation accepts `human` in `approvals` regardless of run mode; the interactive requirement is enforced at execution start, before the bus or agents start.

### Event completion criteria

```yaml
completion:
  events:
    - type: STAGE_COMPLETE
      source: reviewer         # single agent name
    - type: SUMMARY_WRITTEN
      source: [writer, coder]  # all of these must emit the type
    - type: HEARTBEAT
      count: 3                 # any source, 3 times
```

| Field | Required | Notes |
| --- | --- | --- |
| `type` | yes | Event type string to match. |
| `source` | no | Agent name (string) or list of agent names. If a list, every named agent must emit the event. If absent, use `count` semantics. |
| `count` | no | Required number of emissions from any source. Default `1`. Used when `source` is absent. |

A criterion with `source` names is satisfied when every named agent has emitted the event type at least once. A criterion with no `source` is satisfied when the event has been received `count` times from any source.

All declared event criteria and all declared file criteria must be satisfied before the stage completes.

### File completion criteria

```yaml
completion:
  files:
    - path: stages/review/outputs/findings.md
      min_bytes: 10
```

| Field | Required | Notes |
| --- | --- | --- |
| `path` | yes | Path relative to the run directory. |
| `min_bytes` | no | File must be at least this many bytes. Default `0` (existence only). |

## `artifacts`

Declare expected output files. Checked after all stages complete.

```yaml
artifacts:
  - name: findings-report
    path: artifacts/findings.md
    description: "Consolidated review findings."
    required: true
```

| Field | Required | Notes |
| --- | --- | --- |
| `name` | yes | Short identifier for the artifact. |
| `path` | yes | Path relative to the run directory. |
| `description` | no | Human-readable description. |
| `required` | no | Default `true`. If `true`, the run fails when the file is absent. |

## `defaults`

Global timeout and shutdown defaults applied to every stage that does not override them.

```yaml
defaults:
  stage_timeout_seconds: 600
  agent_ready_timeout_seconds: 60
  shutdown_grace_seconds: 10
```

| Field | Default | Notes |
| --- | --- | --- |
| `stage_timeout_seconds` | 600 | Seconds before a stage is declared timed out. |
| `agent_ready_timeout_seconds` | 60 | Seconds the runner waits for all agents to emit `AGENT_READY` after startup. |
| `shutdown_grace_seconds` | 10 | Seconds between SIGTERM and SIGKILL during agent shutdown. |

## Annotated example

```yaml
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: code-review
  description: "Automated code review for Bitbucket pull requests."
  version: "1.0.0"

inputs:
  - name: pr_url
    description: "Bitbucket PR URL."
    required: true
  - name: severity_threshold
    description: "Minimum severity to report."
    required: false
    default: medium

agents:
  - name: reviewer
    role: "Senior code reviewer"
    permission: review_only
    model:
      name: gpt-4o
      provider_base_url: https://gateway.example.com/v1
      offline: false
      api_key_env: GATEWAY_API_KEY
    bootstrap_prompt_file: prompts/reviewer-extra.md

  - name: summariser
    role: "Report summariser"
    permission: review_only
    model:
      name: gpt-4o-mini
      provider_base_url: https://gateway.example.com/v1
      offline: false
      api_key_env: GATEWAY_API_KEY

stages:
  - id: fetch-and-review
    description: "Fetch the PR diff and produce findings."
    agents: [reviewer]
    instructions:
      reviewer: prompts/review.md
    timeout_seconds: 300
    completion:
      events:
        - type: STAGE_COMPLETE
          source: reviewer
      files:
        - path: stages/fetch-and-review/outputs/findings.json
          min_bytes: 2

  - id: summarise
    description: "Summarise the findings into a report."
    agents: [summariser]
    instructions:
      summariser: prompts/summarise.md
    timeout_seconds: 120
    completion:
      events:
        - type: STAGE_COMPLETE
          source: summariser
      files:
        - path: stages/summarise/outputs/report.md
          min_bytes: 10

artifacts:
  - name: review-report
    path: stages/summarise/outputs/report.md
    description: "Final review report."
    required: true

defaults:
  stage_timeout_seconds: 600
  agent_ready_timeout_seconds: 60
  shutdown_grace_seconds: 10
```
