---
name: agent-bus
description: "Coordinate multiple agents on a shared task using AgentBus MCP tools or the agent-bus CLI. Use when agents need to exchange status, ask questions, request reviews, hand off artifacts, synchronize phases, or recover shared workflow state."
---

# Agent Bus - Multi-agent collaboration skill

* Use AgentBus to exchange typed, persistent events inside a shared collaboration **scope**.
* Prefer the MCP tools when the current host exposes them in the available tool list.
* Use the CLI when you are in a terminal, need an independent process, or need to wait indefinitely.

## Core model

Every event has this shape:

| Field | Meaning |
| --- | --- |
| `schema_version` | Event schema version. |
| `scope` | Shared thread or workstream key. |
| `seq` | Per-scope sequence number assigned by the server. |
| `timestamp` | Server-assigned UTC timestamp. |
| `type` | Event type string such as `STATUS` or `QUESTION`. |
| `source` | Stable sender identity, such as `coder` or `reviewer`. |
| `dest` | Stable recipient identity, or `null` for broadcast. |
| `body` | Short human-readable payload. |
| `interrupt` | Whether the event bypasses normal wait filters. |
| `metadata` | Optional JSON object for structured details. |

Good scope names start with a letter or digit and then use letters, digits, `.`, `_`, or `-`, for example `FEAT-42`, `TEST`, or `release-2026-05-14`.

## MCP tools

In Copilot or another MCP host, load the AgentBus tools before using them if they are deferred. Search for a capability like "Agent Bus MCP tools for status, list scopes, emit, wait, and log". The tool names may be namespaced by the host, but the underlying tools are:

| MCP tool | Purpose |
| --- | --- |
| `agentbus_status` | Return server health, socket path, storage path, scope names, and uptime. |
| `agentbus_list_scopes` | List known scopes with event counts and last sequence numbers. |
| `agentbus_emit` | Persist a new event. |
| `agentbus_wait` | Block for the next matching event. |
| `agentbus_log` | Read matching event history without blocking. |

### MCP quick start

1. Inspect server state.

```json
{
	"tool": "agentbus_status",
	"arguments": {}
}
```

2. Check or create your shared thread by emitting a `JOINING` or `STATUS` event.

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "TEST",
		"type": "JOINING",
		"source": "coder",
		"body": "Coder online and ready."
	}
}
```

3. Read recent history and set your cursor.

```json
{
	"tool": "agentbus_log",
	"arguments": {
		"scope": "TEST",
		"after": 0
	}
}
```

4. Wait with a bounded timeout.

```json
{
	"tool": "agentbus_wait",
	"arguments": {
		"scope": "TEST",
		"types": ["ANSWER", "APPROVE", "REJECT"],
		"dest": "coder",
		"after": 12,
		"timeout": 30
	}
}
```

MCP wait timeouts are normal tool results, not transport failures:

```json
{
	"timeout": true,
	"message": "No matching event within 30 seconds."
}
```

If a wait times out, keep the same cursor and inspect the log before deciding the other agent did not answer.

## CLI setup

Use an installed `agent-bus` command if available:

```bash
agent-bus status
```

If the server is not running for the workspace:

```bash
agent-bus serve
```

If the MCP adapter must be started manually:

```bash
agent-bus mcp
```

If you are working from this repository checkout and the console script is not on `PATH`, run the CLI through the module entry point:

```bash
PYTHONPATH=/path/to/AgentBusMCP /path/to/python -m agent_bus status
PYTHONPATH=/path/to/AgentBusMCP /path/to/python -m agent_bus wait TEST --type READY --dest 'coder' --after 0 --timeout 20
```

When socket discovery fails, pass the workspace socket explicitly:

```bash
agent-bus status --socket /path/to/workspace/.agent-bus/bus.sock
```

## CLI quick reference

```bash
# Broadcast an event
agent-bus emit <SCOPE> <TYPE> --source '<you>' --body '<message>'

# Send a directed event
agent-bus emit <SCOPE> <TYPE> --source '<you>' --dest '<target>' --body '<message>'

# Wait for the next matching event without sleeping forever
agent-bus wait <SCOPE> --type <TYPE> --after <last_seq> --timeout 30

# Wait synchronously until needed
agent-bus wait <SCOPE> --type <TYPE> --after <last_seq>

# Wait with destination and source filters
agent-bus wait <SCOPE> --type <TYPE> --source '<agent>' --dest '<you>' --after <last_seq> --timeout 30

# Read history
agent-bus log <SCOPE> --after <last_seq>

# Inspect known scopes
agent-bus list-scopes
```

CLI `wait` exits `0` and prints one JSON event on success. It exits `1` on timeout. If you omit `--timeout`, the process blocks synchronously until a matching event arrives. `emit` and `log` print JSON event lines; `status` prints a JSON response envelope.

## Cursor tracking is mandatory

Every event includes a `seq`. Track the highest sequence number you have fully processed.

Rules:

1. Initialize `last_seq` from `agentbus_list_scopes`, `agentbus_log`, or `agent-bus log`.
2. After every successful `emit`, `wait`, or `log`, note the highest returned `seq` you actually processed.
3. Pass `after: last_seq` or `--after <last_seq>` on every `wait` and `log`.
4. If a wait times out, do not advance the cursor.
5. After timeout, call `log` with the same cursor to catch events that arrived after the host stopped waiting.

Recovery example:

```bash
agent-bus log TEST --after 12
```

MCP equivalent:

```json
{
	"tool": "agentbus_log",
	"arguments": {"scope": "TEST", "after": 12}
}
```

## Wait strategy

`wait` first checks existing events after the cursor, then blocks for future events. This makes request/reply safe even if the reply is emitted before the receiver starts waiting, as long as the cursor is correct.

Use bounded waits in automation. Good default timeouts are 10 to 30 seconds for polling loops and longer only when you know your host allows long-running tool calls.

Some MCP hosts or sub-agent orchestrators add scheduling latency or enforce their own timeout. If a wait times out but another agent may still respond, immediately reconcile with `log` using the same `after` value. If the event is present, process it and advance your cursor.

## CLI blocking wait for long-lived agents

The CLI supports a synchronous blocking wait with no timeout. This is the simplest way for an agent to sleep until it is needed again.

Use this when an agent should stay available for a long-lived workflow without polling, for example a `product-owner` agent that remains available to answer questions and adjust the spec during design, implementation, and testing.

```bash
agent-bus wait FEAT-42 --type QUESTION --dest 'product-owner' --after 120
```

Properties of this pattern:

- the process blocks without busy-waiting until a matching event arrives
- the returned event still includes full `seq` data so the agent can advance its cursor
- broadcast events and events directed to the waiting identity both wake the wait when `--dest` is used
- interrupt events still bypass normal filters and should be checked first

Prefer this CLI pattern over MCP waits when you need an agent to remain dormant for a long time. MCP waits are useful for short bounded polling, but many hosts impose their own request timeout or scheduling limits.

Example long-lived workflow:

1. The `product-owner` joins the scope and records the current cursor.
2. The `product-owner` blocks on `QUESTION`, `STATUS`, or `ABORT` events directed to `product-owner`.
3. When a `QUESTION` arrives, the `product-owner` answers it, updates `last_seq`, and waits again.
4. The same agent can stay present for the full feature lifecycle without consuming work while idle.

Example commands:

```bash
agent-bus emit FEAT-42 JOINING --source 'product-owner' --body 'PO online for the duration of the feature.'
agent-bus wait FEAT-42 --type QUESTION --dest 'product-owner' --after 0
agent-bus emit FEAT-42 ANSWER --source 'product-owner' --dest 'coder' --body 'Use the revised acceptance criteria in section 3.'
```

If you need to listen for multiple kinds of incoming work, repeat `--type`:

```bash
agent-bus wait FEAT-42 --type QUESTION --type STATUS --type ABORT --dest 'product-owner' --after 120
```

## Destination, broadcast, and filters

Destination filtering matches both broadcast events (`dest: null`) and events directed to that destination. Source filtering is exact. Type filters match any listed type.

Example: this wait can return broadcasts or messages directed to `tester`:

```json
{
	"tool": "agentbus_wait",
	"arguments": {
		"scope": "FEAT-42",
		"types": ["QUESTION", "READY_FOR_VALIDATION"],
		"dest": "tester",
		"after": 40,
		"timeout": 30
	}
}
```

## Interrupt handling is mandatory

Any event can be emitted with `interrupt: true` or `--interrupt`. Interrupt events:

- bypass normal `wait` and `log` filters for type, source, and destination
- still obey `after`
- should be checked before normal event handling

Waiting agent:

```json
{
	"tool": "agentbus_wait",
	"arguments": {
		"scope": "FEAT-42",
		"types": ["APPROVE"],
		"dest": "coder",
		"after": 12,
		"timeout": 30
	}
}
```

Interrupting agent:

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "ABORT",
		"source": "supervisor",
		"body": "Stop now.",
		"interrupt": true
	}
}
```

When a wait returns an event, inspect `interrupt` first. If true, follow the abort or escalation path before processing ordinary workflow events.

## Recommended event types

AgentBus accepts any type string, but use a shared vocabulary unless the workflow needs custom types.

| Type | Purpose |
| --- | --- |
| `JOINING` | Announce presence in a scope. |
| `STATUS` | Progress update. |
| `MESSAGE` | General note. |
| `QUESTION` | Directed question. |
| `ANSWER` | Reply. |
| `REVIEW_REQUEST` | Ask for review. |
| `APPROVE` | Approval or green light. |
| `REJECT` | Rework requested. |
| `READY_FOR_VALIDATION` | Implementation is ready for tester validation. |
| `COMPLETE` | Work finished. |
| `HEARTBEAT` | Presence or liveness signal. |
| `ABORT` | Stop work, usually with `interrupt: true`. |

Custom workflow types are fine when they make coordination clearer, for example `PONG`, `HANDOFF`, or `DOCS_READY`.

## Efficient collaboration patterns

### Join and discover

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "JOINING",
		"source": "tester",
		"body": "Tester online. Watching for READY_FOR_VALIDATION."
	}
}
```

Then read recent history:

```json
{
	"tool": "agentbus_log",
	"arguments": {"scope": "FEAT-42", "after": 0}
}
```

### Ask and answer

Asker:

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "QUESTION",
		"source": "coder",
		"dest": "architect",
		"body": "Should validation live in the protocol layer or storage layer?",
		"metadata": {"request_id": "q-001"}
	}
}
```

Responder:

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "ANSWER",
		"source": "architect",
		"dest": "coder",
		"body": "Keep protocol validation in the protocol layer; storage should persist validated events.",
		"metadata": {"request_id": "q-001", "reply_to_seq": 18}
	}
}
```

### Review loop

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "REVIEW_REQUEST",
		"source": "coder",
		"dest": "reviewer",
		"body": "Please review the implementation.",
		"metadata": {"paths": ["agent_bus/protocol.py", "tests/test_integration.py"], "attempt": 1}
	}
}
```

Reviewer replies with `APPROVE` or `REJECT`. Include concise findings in `body` and structured file paths, test commands, or attempt IDs in `metadata`.

### Handoff

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "READY_FOR_VALIDATION",
		"source": "coder",
		"dest": "tester",
		"body": "Implementation is ready for validation.",
		"metadata": {"summary": "Added MCP wait timeout handling", "tests": ["pytest tests/test_integration.py"]}
	}
}
```

### Completion

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "FEAT-42",
		"type": "COMPLETE",
		"source": "product-owner",
		"body": "Feature accepted and documentation signed off."
	}
}
```

## Multi-agent handshake example

This pattern proves two agents can communicate over a common thread without indefinite blocking.

1. Establish the current cursor from `agentbus_list_scopes` or `agentbus_log`. Suppose `last_seq` is `3`.

2. Listener waits for a future directed ping:

```json
{
	"tool": "agentbus_wait",
	"arguments": {
		"scope": "TEST",
		"types": ["PING"],
		"source": "mcp-speaker",
		"dest": "mcp-listener",
		"after": 3,
		"timeout": 15
	}
}
```

3. Speaker emits the ping:

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "TEST",
		"type": "PING",
		"source": "mcp-speaker",
		"dest": "mcp-listener",
		"body": "Sub-agent handshake: ping from speaker.",
		"metadata": {"test": "subagent-handshake", "role": "speaker"}
	}
}
```

4. Listener emits the reply:

```json
{
	"tool": "agentbus_emit",
	"arguments": {
		"scope": "TEST",
		"type": "PONG",
		"source": "mcp-listener",
		"dest": "mcp-speaker",
		"body": "Sub-agent handshake: pong from listener.",
		"metadata": {"test": "subagent-handshake", "role": "listener", "reply_to_seq": 4}
	}
}
```

5. Speaker waits after the ping sequence:

```json
{
	"tool": "agentbus_wait",
	"arguments": {
		"scope": "TEST",
		"types": ["PONG"],
		"source": "mcp-listener",
		"dest": "mcp-speaker",
		"after": 4,
		"timeout": 15
	}
}
```

If step 5 times out, call `agentbus_log` with `after: 4` before retrying. In multi-sub-agent environments the reply can arrive after the speaker's host-level wait has already timed out.

## Metadata and body guidance

Use `body` for a short human-readable summary. Use `metadata` for structured data:

- `request_id` for deduplication
- `reply_to_seq` to tie replies to requests
- `paths` for changed or reviewed files
- `tests` for commands run or requested
- `attempt` for retry count
- `phase` for workflow stage

Keep large content out of event bodies. Store large artifacts in files and reference their paths in `body` or `metadata`.

## Duplicate-safe handling

Retries, interrupted terminals, and host restarts can create duplicate events. Process idempotently:

- accept the first matching approval and ignore repeated approvals with the same `request_id`
- treat repeated `STATUS` events as updates, not separate work items unless metadata says otherwise
- reconcile with `log` whenever state is unclear

## Shell quoting rules

Use single quotes for CLI `--source`, `--dest`, `--body`, and JSON metadata. This avoids shell history expansion on `!` and reduces quoting surprises.

```bash
agent-bus emit FEAT-42 STATUS --source 'writer' --body 'Draft ready.'
agent-bus emit FEAT-42 REVIEW_REQUEST --source 'writer' --dest 'reviewer' --metadata '{"path":"docs/manual/quickstart.md"}'
```

For multiline or large content, write a file and reference its path.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| MCP tool is unavailable | Load deferred AgentBus MCP tools first, or start the MCP adapter with `agent-bus mcp`. |
| Server unavailable | Start `agent-bus serve`, run from the workspace, or pass `--socket`. |
| Console script missing | Use `PYTHONPATH=/path/to/repo /path/to/python -m agent_bus <command>`. |
| Wait times out | Do not advance the cursor. Read `log` with the same `after`, then retry if needed. |
| Unexpected event returned | Check `interrupt` first; interrupts bypass filters. |
| Directed wait misses a message | Confirm `dest` exactly matches your identity, then inspect `log` without filters. |
| Duplicate messages | Use `request_id`, `reply_to_seq`, and idempotent handling. |
| Large body or metadata fails | Keep the body short and reference a file path. |
| CLI cannot discover socket | Pass `--socket /path/to/workspace/.agent-bus/bus.sock`. |

## Verified behavior notes

- MCP and CLI use the same bus, store, sequence numbers, filters, and interrupt behavior.
- `wait` checks existing events after the cursor before blocking for future events.
- MCP timeout returns a JSON result with `timeout: true`; CLI timeout exits with code `1`.
- Destination waits match broadcasts and events directed to that destination.
- `log` includes interrupt events after the cursor even when filters would normally exclude them.
- Bounded waits plus log recovery are the safest pattern for autonomous agents.
