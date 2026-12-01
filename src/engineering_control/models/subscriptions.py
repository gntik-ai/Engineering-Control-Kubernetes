"""A question answered by a subscription instead of an API account.

The model client asks API accounts over HTTP. A subscription has no such door: its
client runs in a sandbox, signed in. So a question whose model is a subscription's is
handed to the sandbox runs as a run of one step, and awaited here. The answer is held to
the same shape as any other; what it cost is nothing beyond the subscription.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any, Final, Protocol
from uuid import UUID

from engineering_control.models import shape

# The clients a subscription is used through, as their accounts are called.
SUBSCRIPTIONS: Final = ("claude", "chatgpt")
CALLED: Final = {"claude": "Claude subscription", "chatgpt": "ChatGPT subscription"}
# How long a question may take once it is sent: a sandbox starts, and the client answers.
WAIT_SECONDS: Final = 420
# How long a question waits in the line for an account, for an asker that keeps a claim
# of its own that would lapse meanwhile. An asker that says it is patient waits for as
# long as its turn takes.
LINE_SECONDS: Final = 600
# While it waits, how often it is looked whether an account of the subscription is still
# signed in: one that is not gives no turn at all.
READY_EVERY: Final = 30.0
POLL_SECONDS: Final = 2.0
ENDED: Final = ("succeeded", "failed", "cancelled")
# What ended a question because of the account, and not because of the question.
ACCOUNT: Final = frozenset({"sign_in_required", "signed_out", "limited", "no_account"})


class QuestionRuns(Protocol):
    def subscription_ready(self, provider: str) -> bool: ...

    def start_question(
        self,
        *,
        provider: str,
        model: str,
        system: str,
        prompt: str,
        title: str,
        who: dict[str, str] | None = None,
    ) -> UUID: ...

    def question_state(self, run_id: UUID) -> dict[str, Any]: ...

    def forget_question(self, run_id: UUID) -> None: ...

    def request_cancel(self, run_id: UUID) -> dict[str, Any]: ...


def is_subscription(provider: str) -> bool:
    return provider in SUBSCRIPTIONS


class Refused(Exception):
    """No answer from a subscription: ``label`` as the model client names its failures."""

    def __init__(self, label: str, detail: str) -> None:
        super().__init__(detail)
        self.label, self.detail = label, detail


async def ask(
    runs: QuestionRuns,
    provider: str,
    model: str,
    system: str,
    prompt: str,
    schema: dict[str, Any],
    *,
    wait: float = WAIT_SECONDS,
    poll: float = POLL_SECONDS,
) -> dict[str, Any]:
    """Put the question to a subscription of that client and wait for what it says.
    Returns the answer as data, its text, the account and the tokens it counted."""
    if not await asyncio.to_thread(runs.subscription_ready, provider):
        raise Refused("no_account", f"No {CALLED.get(provider, provider)} is signed in.")
    began = time.monotonic()
    # Who asks goes with the question: its ticket is written where it takes an account.
    from engineering_control.models import calls

    asked = calls.who()
    called = CALLED.get(provider, provider)
    run = await asyncio.to_thread(
        runs.start_question,
        provider=provider,
        model=model,
        system=system,
        prompt=prompt,
        title=f"A question to {called}",
        **({"who": asked.as_data()} if asked is not None else {}),
    )
    line = None if asked is not None and asked.patient else float(LINE_SECONDS)
    # The time it may take is counted from when it is sent, not while it waits its turn.
    sent: float | None = None
    looked = began
    try:
        while True:
            found = await asyncio.to_thread(runs.question_state, run)
            if found["state"] in ENDED:
                break
            now = time.monotonic()
            # A run that does not say whether it was sent is taken as sent at once.
            if sent is None and found.get("sent", True):
                sent = now
            if sent is not None and now - sent > wait:
                await asyncio.to_thread(runs.request_cancel, run)
                raise Refused(
                    "busy",
                    f"The {called} did not answer within {int(wait // 60)} minutes of being asked.",
                )
            if sent is None and line is not None and now - began > line:
                await asyncio.to_thread(runs.request_cancel, run)
                raise Refused(
                    "busy",
                    f"The {called} had no account free within {int(line // 60)} minutes: "
                    "other calls were in front. It is asked again later.",
                )
            if sent is None and now - looked > READY_EVERY:
                looked = now
                if not await asyncio.to_thread(runs.subscription_ready, provider):
                    await asyncio.to_thread(runs.request_cancel, run)
                    raise Refused("no_account", f"No {called} is signed in any more.")
            await asyncio.sleep(poll)
    except asyncio.CancelledError:
        # Whoever asked gave up: the question leaves the line, or its sandbox is stopped.
        with contextlib.suppress(Exception):
            runs.request_cancel(run)
        raise
    finally:
        await asyncio.to_thread(runs.forget_question, run)
    started = sent if sent is not None else began
    output = found.get("output") or {}
    text = str(output.get("answer") or "")
    if found["state"] != "succeeded" or not text:
        outcome = str(found.get("step_outcome") or found.get("outcome") or "")
        if outcome == "held":
            # Its turn came and its project had no review tokens for it: it was not sent.
            raise Refused("held", str(found.get("detail") or "The project has no room for it."))
        if found["state"] == "cancelled" and sent is None:
            # Stopped while it waited its turn: its run left the line.
            raise Refused("taken", "The question was taken out of the line before it was sent.")
        label = "no_account" if outcome in ACCOUNT else "refused"
        raise Refused(label, str(found.get("detail") or "The subscription gave no answer."))
    data = shape.read_object(text)
    why = "it was no JSON object" if data is None else shape.problem(schema, data)
    if data is None or why:
        raise Refused("invalid", f"The answer did not have the asked shape: {why}.")
    counted = output.get("usage")
    used: dict[str, Any] = counted if isinstance(counted, dict) else {}
    return {
        "data": data,
        "text": text,
        "account_id": found.get("account_id"),
        "account": found.get("account") or "",
        "usage": {
            "input": int(used.get("input") or 0),
            "output": int(used.get("output") or 0),
            "tokens": int(used.get("input") or 0) + int(used.get("output") or 0),
            "cost": 0.0,
        },
        "seconds": time.monotonic() - started,
    }
