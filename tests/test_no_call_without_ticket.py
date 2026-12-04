"""Nothing asks a model without a ticket.

Two doors lead to a model: a question to an account with an API key (the model client's
one call), and a step in a sandbox that is given an account (the lease). Each leaves a
ticket before anything is sent, and where the ticket cannot be written nothing is sent.
A third way hands many questions to a provider at once, and is a record of its own: a
batch. These tests read the code for any other way, and fail when one is added.

The ranking service of the cluster is no provider's model: it has no account and no lane.
"""

import ast
import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

import engineering_control
from engineering_control.db.models import ModelCall, ProviderAccount, SandboxStep
from engineering_control.models import calls
from engineering_control.models.providers import BY_KEY
from engineering_control.models.service import UNWRITTEN, Models, Question, _Held
from engineering_control.models.wire import Wire, WireError
from tests.test_sandbox_delivery import world  # noqa: F401 - ``world`` is a fixture

SRC = Path(engineering_control.__file__).parent
# What sends a question to a provider, and the one place each may be called from.
SENDS = {
    "anthropic_api.complete": ("models/service.py", "Models._call"),
    "openai_style.complete": ("models/service.py", "Models._call"),
    "decisions.complete": ("models/service.py", "Models._call"),
    # The one call is made only when its turn in the line has come ...
    "self._call": ("models/service.py", "Models._waited"),
    # ... and that is waited for only by what wrote the ticket.
    "self._waited": ("models/service.py", "Models._patient"),
}
# What hands a batch to a provider: only where a batch is recorded.
BATCHES = ("anthropic_api.batch_create", "openai_batch.create", "google_batch.create")
# The modules that speak a provider's protocol, and who may use them.
WIRES = ("anthropic_api", "openai_style", "openai_batch", "google_batch")
HOSTS = ("api.anthropic.com", "api.openai.com", "openrouter.ai", "generativelanguage.googleapis")
# Where a provider's address may be written: the model client, the gateway a sandbox's
# client goes through with its step's grant, the list of hosts a sandbox may reach, and
# the name of a claim in a sign-in.
NAMED_IN = ("models/", "gateway/", "config.py", "dashboard/accounts.py", "sandbox/")


def _dotted(node: ast.expr) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _calls() -> Iterator[tuple[str, str, str, int]]:
    """Every call in the code: the file, the function it is made in, what is called."""
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text())
        where: list[str] = []

        def walk(node: ast.AST, path: Path = path, where: list[str] = where) -> Iterator[Any]:
            named = isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
            if named:
                where.append(node.name)  # type: ignore[attr-defined]
            if isinstance(node, ast.Call):
                yield (
                    path.relative_to(SRC).as_posix(),
                    ".".join(where),
                    _dotted(node.func),
                    node.lineno,
                )
            for child in ast.iter_child_nodes(node):
                yield from walk(child)
            if named:
                where.pop()

        yield from walk(tree)


def test_a_provider_is_sent_a_question_from_one_place_behind_a_ticket() -> None:
    found = {name: [] for name in SENDS}
    for file, function, called, line in _calls():
        # A method of the model client is its own: other classes have a ``_call`` too.
        if called in SENDS and (not called.startswith("self.") or file == SENDS[called][0]):
            found[called].append((file, function, line))
    for name, (file, function) in SENDS.items():
        assert found[name], f"{name} is not called at all: the test reads the wrong code"
        elsewhere = [
            f"{at}:{line} in {inside or 'the module'}"
            for at, inside, line in found[name]
            if at != file or not inside.startswith(function)
        ]
        assert not elsewhere, (
            f"{name} sends a question to a model and is called outside {function}: "
            f"{', '.join(elsewhere)}. A call to a model is made through Models.ask, which "
            "writes its ticket and waits for its turn in the line."
        )
    # The ticket is written before the call's turn is waited for, and none is no turn.
    source = (SRC / "models/service.py").read_text()
    begins, ends = source.index("    async def _patient("), source.index("    async def _waited(")
    patient = source[begins:ends]
    assert patient.index("calls.joined") < patient.index("if ticket is None:")
    assert patient.index("if ticket is None:") < patient.index("self._waited(")


def test_a_batch_is_handed_over_only_where_it_is_recorded() -> None:
    made = [(file, called) for file, _function, called, _line in _calls() if called in BATCHES]
    assert {called for _file, called in made} == set(BATCHES)
    assert {file for file, _called in made} == {"models/batches.py"}
    assert "ModelBatch(" in (SRC / "models/batches.py").read_text()


def test_only_the_model_client_speaks_to_a_provider() -> None:
    for path in sorted(SRC.rglob("*.py")):
        file = path.relative_to(SRC).as_posix()
        text = path.read_text()
        tree = ast.parse(text)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[-1] for alias in node.names}
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {alias.name for alias in node.names}
                imported.add((node.module or "").split(".")[-1])
        if not file.startswith("models/"):
            used = sorted(imported & {*WIRES, "anthropic", "openai"})
            assert not used, (
                f"{file} imports {', '.join(used)}: only the model client speaks a "
                "provider's protocol, so that every call has a ticket."
            )
        if not file.startswith(NAMED_IN):
            named = [host for host in HOSTS if host in text]
            assert not named, f"{file} names {', '.join(named)}: a provider is asked by Models."


ASKED = Question((("openai", "gpt"),), "Sort it.", "The record.", {"type": "object"})


def test_a_question_whose_ticket_cannot_be_written_is_not_sent(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = Models(world.sessions, b"k" * 32)
    held = _Held(uuid4(), "A key", BY_KEY["openai"], "https://api", "key", {})
    sent: list[str] = []

    async def answer(*_given: Any, **_more: Any) -> Wire:
        sent.append("sent")
        return Wire("{}", "gpt", 1, 1, 0)

    models._call = answer  # type: ignore[method-assign]
    monkeypatch.setattr(calls, "joined", lambda *_given, **_more: None)
    with pytest.raises(WireError) as refused:
        asyncio.run(models._patient(held, "gpt", ASKED, "p"))
    assert (refused.value.kind, refused.value.detail) == ("busy", UNWRITTEN)
    assert sent == []
    # Nor is a call let through that waits without one, or whose ticket is gone.
    assert calls.enter(world.sessions, None, held.id) == calls.Turn(False, why="unwritten")
    assert calls.enter(world.sessions, uuid4(), held.id) == calls.Turn(False, why="unwritten")
    # A line that cannot be read sends nothing: the call looks again.
    monkeypatch.undo()
    ticket = calls.joined(world.sessions, provider="openai", model="gpt", account=held.id)

    def broken(*_given: Any, **_more: Any) -> bool:
        raise RuntimeError("the database is away")

    monkeypatch.setattr(calls, "draining", broken)
    turn = calls.enter(world.sessions, ticket, held.id)
    assert (turn.sent, turn.again) == (False, calls.UNREAD_POLL_SECONDS)
    monkeypatch.undo()
    assert calls.enter(world.sessions, ticket, held.id).sent
    assert sent == []


def test_a_step_whose_ticket_cannot_be_written_is_given_no_account(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with world.sessions.begin() as session:
        account = ProviderAccount(
            name="claude one",
            provider="claude",
            state="ready",
            credential_generation=1,
            max_concurrent=1,
        )
        session.add(account)
        session.flush()
        account_id = account.id
    run = world.runs.start_question(
        provider="claude", model="haiku", system="You sort.", prompt="The record.", title="Q"
    )
    step = world.runs.work_of(run).step_id
    written = calls.step_sent

    def unwritten(*_given: Any, **_more: Any) -> None:
        raise RuntimeError("the ticket cannot be written")

    monkeypatch.setattr(calls, "step_sent", unwritten)
    assert world.runs.lease(step) is None
    with world.sessions() as db:
        assert db.get(SandboxStep, step).account_id is None
        (waits,) = db.query(ModelCall).filter_by(step_id=step).all()
        assert (waits.state, waits.account_id) == ("waiting", None)
    # Nor where the ticket that waits could not be written either.
    monkeypatch.setattr(calls, "step_waits", unwritten)
    assert world.runs.lease(step) is None
    monkeypatch.undo()
    assert calls.step_sent is written
    lease = world.runs.lease(step)
    assert lease is not None and lease.account_id == account_id
    with world.sessions() as db:
        (out,) = db.query(ModelCall).filter_by(step_id=step).all()
        assert (out.state, out.account_id) == ("out", account_id)
