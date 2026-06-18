"""The Ralph loop: the runner drives an agent through one bounded task at a time.

The runner builds a prompt, invokes the agent once, then checks a structural exit
criterion against the bus (RL-006). If the criterion is not met it re-invokes with
an explicit imperative and concrete emit examples (RL-007), bounded by a re-prompt
cap; on exhaustion it fails the stage visibly (RL-011). Agents only emit — they
never wait on the bus.
"""

from __future__ import annotations

import logging
from typing import Callable, Sequence

from .bus import BusClient, Event
from .dod import DodResult


LOG = logging.getLogger(__name__)


# (agent_name, prompt) -> process return code. Supplied by AgentManager.invoke_once.
InvokeFn = Callable[[str, str], int]


class StageFailed(RuntimeError):
    def __init__(self, stage_id: str, reason: str) -> None:
        super().__init__(f"stage {stage_id} failed: {reason}")
        self.stage_id = stage_id
        self.reason = reason


def _emit_examples(types: Sequence[str], reply_to: int) -> str:
    lines = []
    for t in types:
        lines.append(
            f"  agent-bus emit <scope> {t} --source <you> "
            f"--in-reply-to {reply_to} --body \"<your {t.lower()} text>\""
        )
    return "\n".join(lines)


def _reprompt(base_prompt: str, *, types: Sequence[str], reply_to: int) -> str:
    joined = " or ".join(f"`{t}`" for t in types)
    return (
        f"{base_prompt}\n\n"
        f"---\n\n"
        f"## You are NOT done yet\n\n"
        f"You have not emitted the required event. You MUST emit exactly one of "
        f"{joined} in reply to message seq {reply_to}, then stop. Do not poll or "
        f"wait on the bus. For example:\n\n"
        f"{_emit_examples(types, reply_to)}\n"
    )


def drive_emit(
    *,
    bus: BusClient,
    invoke: InvokeFn,
    agent: str,
    base_prompt: str,
    reply_to: int,
    types: Sequence[str],
    reprompt_cap: int,
    stage_id: str,
    after: int = 0,
) -> Event:
    """Drive `agent` until it emits one of `types` in reply to `reply_to`.

    Used for reviewers (APPROVE/COMMENT vs a draft) and responders (ANSWER vs a
    question). Returns the satisfying event. Raises StageFailed on exhaustion.
    """

    def check() -> Event | None:
        return bus.find_reply(source=agent, types=types, in_reply_to=reply_to, after=after)

    existing = check()
    if existing is not None:
        LOG.info("agent %s already emitted %s in reply to %d", agent, existing.type, reply_to)
        return existing

    for attempt in range(reprompt_cap):
        prompt = base_prompt if attempt == 0 else _reprompt(base_prompt, types=types, reply_to=reply_to)
        invoke(agent, prompt)
        hit = check()
        if hit is not None:
            return hit
        LOG.warning("agent %s did not emit %s after attempt %d/%d", agent, list(types), attempt + 1, reprompt_cap)

    reason = (
        f"{agent} did not emit one of {list(types)} in reply to seq {reply_to} "
        f"after {reprompt_cap} attempts"
    )
    bus.emit("STAGE_FAILED", source="runner", body=reason, metadata={"stage_id": stage_id})
    raise StageFailed(stage_id, reason)


def drive_producer(
    *,
    invoke: InvokeFn,
    agent: str,
    base_prompt: str,
    dod_check: Callable[[], DodResult],
    reprompt_cap: int,
    stage_id: str,
    bus: BusClient,
    force_invoke: bool = False,
) -> DodResult:
    """Drive a producer until its definition of done passes (RL-003/RL-017).

    Failed-check output is folded into the next prompt (RL-007). Raises
    StageFailed on exhaustion.
    
    If force_invoke is True, invoke the agent at least once even if DoD is already
    satisfied (used when reviewers emit COMMENT feedback that needs incorporation).
    """
    result = dod_check()
    if result.ok and not force_invoke:
        LOG.info("producer %s: definition of done already satisfied", agent)
        return result

    for attempt in range(reprompt_cap):
        if attempt == 0:
            prompt = base_prompt
        else:
            prompt = (
                f"{base_prompt}\n\n---\n\n## Your previous attempt did not pass\n\n"
                f"The following definition-of-done checks failed. Fix them, then stop:\n\n"
                f"{result.feedback()}\n"
            )
        invoke(agent, prompt)
        result = dod_check()
        if result.ok:
            return result
        LOG.warning("producer %s: DoD not met after attempt %d/%d", agent, attempt + 1, reprompt_cap)

    reason = f"{agent} did not satisfy its definition of done after {reprompt_cap} attempts:\n{result.feedback()}"
    bus.emit("STAGE_FAILED", source="runner", body=reason, metadata={"stage_id": stage_id})
    raise StageFailed(stage_id, reason)


def await_human_verdict(
    *,
    bus: BusClient,
    reply_to: int,
    types: Sequence[str],
    stage_id: str,
    wait_slice_seconds: float = 1.0,
    is_aborted: Callable[[], bool] | None = None,
    source: str = "human",
    after: int = 0,
) -> Event:
    """Block until `source` emits one of `types` in reply to `reply_to`.

    No deadline: returns only on a matching verdict or abort. Mirrors
    drive_emit's structural check (find_reply) but never invokes a process.
    """

    def check() -> Event | None:
        return bus.find_reply(source=source, types=types, in_reply_to=reply_to, after=after)

    existing = check()
    if existing is not None:
        return existing

    while True:
        if is_aborted is not None and is_aborted():
            raise StageFailed(stage_id, "aborted by human")
        event = bus.wait(
            types=list(types),
            source=source,
            in_reply_to=reply_to,
            after=after,
            timeout=wait_slice_seconds,
        )
        if event is not None:
            return event
        # timeout slice expired with no match: re-check (covers races) and loop
        hit = check()
        if hit is not None:
            return hit
