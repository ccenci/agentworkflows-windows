---
name: agentic-workflow
description: "Author or modify an agentic-workflow YAML and its prompt templates for the runner in this repo. Use when creating a new workflow package, adding agents or stages, designing multi-agent coordination, or wiring stage completion criteria. Do NOT use this skill for AgentBus protocol mechanics (use the agent-bus skill) or Bitbucket/Jira/Confluence access (use those skills)."
---

# Agentic workflow authoring skill

Use this skill to create or change a `workflow.yaml` and its prompt templates
for the runner in `runner/`. The schema is `runner/schemas/workflow-v1.json`
(JSON Schema Draft 2020-12). Always validate against it before trusting a
workflow document.

A workflow package lives under `workflows/<name>/`:

```
workflows/<name>/
  workflow.yaml
  inputs.yaml.template      # documents runtime inputs (no secrets)
  prompts/
    <agent>-bootstrap.md    # optional per-agent persistent context
    <stage>-<agent>.md      # stage instruction, one per (agent, stage)
```

---

## Step-by-step authoring process

### 1. Clarify the task

| Question | Drives |
| --- | --- |
| What repeatable task does this automate? | Stage breakdown and agent roles. |
| What are the runtime inputs? (URLs, paths, flags) | `inputs:` declarations. |
| How many agents? What distinct roles? | One agent per concern. |
| Can any agent change code, or are all read-only? | `permission:` per agent. |
| What proves a stage is done? (files, events) | `completion:` criteria. |
| Which model and gateway? | `model.name`, `model.provider_base_url`. |

Make reasonable defaults for anything unanswered, and flag them explicitly.

### 2. Design the agent roster

- One agent per distinct role (`product-owner`, `architect`, `tester`, …).
- Name pattern `^[a-z0-9][a-z0-9._-]*$`, max 64 chars, unique.
- Default permission is `review_only`. Set `code_suggestion_allowed` only when
  the agent must edit files **and** its model is Copilot-approved.
- Reuse model config across agents when possible.

```yaml
- name: <agent>
  role: "<one-sentence role>"
  description: "<optional human description>"
  permission: review_only            # or code_suggestion_allowed
  model:
    name: <model-id>
    provider_base_url: <url>         # optional
    offline: false                   # optional, default false
    api_key_env: COPILOT_PROVIDER_API_KEY   # optional, this is the default
  bootstrap_prompt_file: prompts/<agent>-bootstrap.md   # optional
```

| Single agent when… | Split into multiple when… |
| --- | --- |
| Linear task, no parallel work | Roles have different permissions |
| One model suffices | Different models suit different steps |
| No independent review needed | One agent's output feeds the next |

### 2a. Write extra bootstrap prompt files

`bootstrap_prompt_file` is appended **after** the standard event-loop contract.
Use it for context that is true every run — not stage-specific tasks.

Include: repository layout; ownership boundaries (which dirs this agent owns);
coordination protocol (custom events it sends/waits for); coding conventions;
tool availability; hard constraints (dirs it must never touch).

Do NOT include: stage task descriptions (those go in the stage prompt); runtime
values (those are `inputs`); secrets (injected as env vars).

### 3. Break the task into stages

Stages execute in **declaration order** (there is no `depends_on`; ordering is
positional). Each stage dispatches to one or more agents.

```yaml
- id: <stage>                        # ^[a-z0-9][a-z0-9._-]*$, unique
  description: "<what this stage does>"
  agents: [<agent>...]
  instructions:
    <agent>: prompts/<stage>-<agent>.md
  timeout_seconds: 600               # optional; overrides defaults
  completion:
    events:
      - type: STAGE_COMPLETE
        source: <agent>              # one agent must emit
      - type: STAGE_COMPLETE
        source: [agent-a, agent-b]   # all listed agents must emit
    files:
      - path: stages/<stage>/outputs/<file>
        min_bytes: 10
```

If `completion.events` is omitted, the default is one `STAGE_COMPLETE` per
participating agent, sourced from that agent.

### 4. Write the stage prompt files

Each file is delivered verbatim as the `body` of a `STAGE_INSTRUCTION` event.
State: what to do, what to read, what to write, and the output format. End with
the exact `agent-bus emit … STAGE_COMPLETE` command including `--metadata`
containing `stage_id`.

Substitution variables available in every stage instruction:
- `{run_dir}` — root of the run directory.
- `{outputs_dir}` — `{run_dir}/stages/<stage>/outputs` — write files here.
- `{inputs.<name>}` — resolved workflow input values.

### 5. Validate

```bash
.github/.venv/bin/runner validate workflows/<name>/workflow.yaml
```

Returns non-zero on any schema or referential error (unknown agent in a stage,
bad pattern, duplicate id, missing required field). Expected success:

```
OK: workflow=<name> agents=<N> stages=<N>
```

### 6. Dry-run to verify prompts

```bash
.github/.venv/bin/runner run workflows/<name>/workflow.yaml \
  --input inputs.yaml --run-dir ./dry-run --dry-run
cat ./dry-run/agents/<agent>/bootstrap.md
cat ./dry-run/inputs.normalized.json
```

---

## Rules the runner enforces

1. **All declared exit criteria must pass** for a stage to advance. Default
   (when `completion.events` is empty) is one `STAGE_COMPLETE` per participating
   agent, sourced from that agent.
2. **Stage failure aborts the run.** A `STAGE_FAILED` from any participating
   agent or any stage timeout triggers `WORKFLOW_ABORT` and shuts down every
   agent.
3. **All agents start at the beginning** of the run. They read the bootstrap
   prompt, emit `AGENT_READY`, and idle on AgentBus until they receive a
   directed `STAGE_INSTRUCTION`.
4. **Permission gating:** `review_only` agents MUST NOT produce code changes.
   Only set `code_suggestion_allowed` when the model is Copilot-approved.
5. **Files are relative to the run directory.** `completion.files` and
   `artifacts` paths resolve under `<run_dir>/`. Agents write stage outputs
   under `<run_dir>/stages/<id>/outputs/` (the runner sets `outputs_dir` in the
   instruction metadata) and final artifacts under `<run_dir>/artifacts/`.

---

## Multi-agent coordination within a stage

Agents in the same stage share the bus scope and can exchange **custom event
types**. The runner only inspects completion-criteria events; everything else is
agent-to-agent. Agents may run as many coordination rounds as needed before the
stage closes.

### Pattern: one owner closes the stage, others review

The most reliable collaborative pattern. One "owner" holds the pen on the output
file and emits `STAGE_COMPLETE`. Reviewers do their work and emit a domain event
(`REVIEW_DONE`) — they do NOT emit `STAGE_COMPLETE`. The owner waits for all
reviewers before finalising. This avoids races.

```
owner       ──DRAFT_READY──────────►  (broadcast)
reviewer-a  ──CLARIFICATION_REQUEST─►  owner   (directed)
owner       ──CLARIFICATION_RESPONSE►  reviewer-a (directed)
reviewer-a  ──REVIEW_DONE───────────►  (broadcast)
reviewer-b  ──REVIEW_DONE───────────►  (broadcast)
owner   (waits for REVIEW_DONE from all reviewers, updates file, then…)
owner       ──STAGE_COMPLETE────────►  (broadcast)
```

```yaml
completion:
  events:
    - type: STAGE_COMPLETE
      source: owner
  files:
    - path: stages/<stage>/outputs/<file>
      min_bytes: 10
```

### Pattern: independent parallel work

Agents produce unrelated outputs and each closes itself:

```yaml
completion:
  events:
    - type: STAGE_COMPLETE
      source: [agent-a, agent-b]
  files:
    - path: stages/<stage>/outputs/a.md
      min_bytes: 10
    - path: stages/<stage>/outputs/b.md
      min_bytes: 10
```

### Custom event type conventions

Free-form UPPER_SNAKE_CASE strings, documented in each agent's bootstrap file.
The runner ignores them.

| Name | Direction | Meaning |
| --- | --- | --- |
| `DRAFT_READY` | broadcast | Owner wrote a draft; reviewers may begin. |
| `CLARIFICATION_REQUEST` | directed | Reviewer asks the owner a question. |
| `CLARIFICATION_RESPONSE` | directed | Owner answers a clarification. |
| `REVIEW_DONE` | broadcast/directed | Reviewer is satisfied; owner may proceed. |

### Reading outputs from earlier stages

Later-stage prompts read earlier outputs by path:
`{run_dir}/stages/<earlier-stage>/outputs/<file>`. State these dependencies
explicitly in the prompt.

### Timeout sizing

| Stage type | `timeout_seconds` |
| --- | --- |
| Single agent, read/analyse | 300 |
| Single agent, code changes | 600 |
| Multi-agent, one review round | 900 |
| Multi-agent, clarification loop | 1800 |

---

## SDLC pattern: requirements → design+testplan → implementation → docs

A gated change pipeline with owners and reviewers per stage. A worked,
schema-valid example lives at `workflows/code-update/`.

| Agent | Permission | Owns | Reviews in |
| --- | --- | --- | --- |
| `product-owner` | review_only | requirements | — |
| `architect` | review_only | design | requirements |
| `tester` | review_only | test plan + tests | requirements, implementation |
| `implementer` | code_suggestion_allowed | source + tests | — |
| `documenter` | review_only | user docs | — |

```
Stage 1 requirements:        product-owner owns; architect + tester review
                             (CLARIFICATION_REQUEST → CLARIFICATION_RESPONSE →
                              REVIEW_DONE), owner emits STAGE_COMPLETE.
Stage 2 design-and-testplan: architect + tester work in parallel, each emits
                             STAGE_COMPLETE independently.
Stage 3 implementation:      implementer owns; tester reviews against testplan;
                             implementer emits STAGE_COMPLETE after REVIEW_DONE.
Stage 4 documentation:       documenter owns alone, emits STAGE_COMPLETE.
```

Stage 1 and 3 completion criteria target only the owner's `STAGE_COMPLETE`.
Stage 2 targets `STAGE_COMPLETE` from `[architect, tester]`.

---

## Prompt template conventions

- One file per (agent, stage). Reuse a single file across agents in the same
  stage only when their work is identical.
- Tell the agent which run-dir paths to read and which to write.
- End every prompt with the exact `agent-bus emit … STAGE_COMPLETE` command
  shape, including `--metadata` containing `stage_id`.
- Reviewer prompts end with `REVIEW_DONE`, not `STAGE_COMPLETE`.
- Never embed secrets, tokens, or full source files in prompts.

---

## Quality checklist

**Schema & structure**
- [ ] `runner validate` exits 0.
- [ ] Agent names and stage ids match `^[a-z0-9][a-z0-9._-]*$`; no duplicates.
- [ ] Every agent referenced in a stage is declared in `agents`.

**Agent design**
- [ ] Each agent has a single-responsibility `role`.
- [ ] `code_suggestion_allowed` is set only where file edits are needed.
- [ ] Agents needing repo context have a `bootstrap_prompt_file` documenting
      ownership, coordination protocol, and hard constraints.

**Stage design**
- [ ] Every stage has a `completion.files` criterion on a non-trivial output.
- [ ] `timeout_seconds` covers the LLM work plus coordination rounds.
- [ ] Multi-agent stages designate one owner for `STAGE_COMPLETE`; reviewers
      emit a domain event instead.
- [ ] Later-stage prompts reference correct `{run_dir}/stages/<id>/outputs/…`.

**Inputs & outputs**
- [ ] Required `inputs` are declared with meaningful `description`s.
- [ ] At least one `artifacts` entry points to the final deliverable.
- [ ] `api_key_env` names the correct API-key environment variable.

---

## Containerizing a new workflow

Each workflow ships as its own image FROM the runner base:

```dockerfile
ARG BASE_IMAGE=agentic/runner-base:dev
FROM ${BASE_IMAGE}
USER root
COPY <pkg>/workflow.yaml /workflow/workflow.yaml
COPY <pkg>/prompts/      /workflow/prompts/
RUN chown -R valimar-ci:valimar-ci /workflow
USER valimar-ci
ENTRYPOINT ["runner"]
CMD ["run", "/workflow/workflow.yaml", "--input", "/run/inputs.yaml", "--run-dir", "/run"]
```

Build context is the repo root so the workflow image can pull in skills it
needs (e.g. the bitbucket skill at `.github/skills/bitbucket/`).

---

## When NOT to extend the engine

- AgentBus protocol mechanics → use the agent-bus skill, not the runner.
- Bitbucket / Jira / Confluence access → workflow-specific integration or the
  existing skills, not `runner/`.
- One-off shell glue → keep it in the workflow package.

The runner stays generic. Push domain logic out to workflows.

---

## Reference

| Resource | Path |
| --- | --- |
| Workflow YAML reference | `docs/manual/workflow-reference.md` |
| Agent event loop & bus API | `docs/manual/agent-guide.md` |
| CLI usage | `docs/manual/cli-reference.md` |
| JSON Schema | `runner/schemas/workflow-v1.json` |
| Bootstrap template | `runner/prompts/agent-bootstrap.md` |
| Worked SDLC example | `workflows/code-update/` |
