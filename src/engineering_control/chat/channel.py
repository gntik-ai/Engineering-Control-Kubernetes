"""The chat channel: one conversation with the administrator in a messaging app.

It carries three kinds of message. What the administrator writes: a fixed command
(``/status``, ``/inbox``, ``/runs``, ``/queues``, ``/bugs``, ``/digest``, ``/help``) is
answered by the platform itself; anything else is a message to the supervisor, in the same
conversation as the console's panel. What the platform tells them: the supervisor's replies
to what they wrote here, things that wait for them, runs that failed, queues that stopped,
a critical bug that arrived. And once a day, a digest.

Only the administrator is answered: one user id, in a private chat. Anyone else is ignored
without a reply. What the supervisor proposed can be accepted or rejected with a button;
publishing a change needs the password and is done in the console, to which the message
links.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import (
    auto_checks,
    bug_numbers,
    organize_auto,
    service_follow,
)
from engineering_control.dashboard.planning_drift import digest_lines
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
)
from engineering_control.db.models import (
    ChatDelivery,
    ChatState,
    ModelBatch,
    ProviderAccount,
    RunEvent,
    SandboxRun,
    SupervisorAction,
    SupervisorMessage,
    WorkQueue,
)
from engineering_control.flow_library import DELIVER, WORK_KINDS
from engineering_control.models.providers import BY_KEY as API_BY_KEY
from engineering_control.sandbox.queues import Queues
from engineering_control.sandbox.runs import CONVERSATION, Runs
from engineering_control.supervisor import by_rule, standing
from engineering_control.supervisor.conversation import Conversation
from engineering_control.supervisor.tools import Toolbox

LOG = structlog.get_logger(__name__)
HELP: Final = (
    "Write to me as you would in the console's panel: I pass it to the supervisor and bring "
    "back its answer.\n\n"
    "These I answer myself, at once:\n"
    "/status — what runs and what waits for you\n"
    "/inbox — everything that waits for you\n"
    "/runs — the latest runs\n"
    "/queues — the queues and how far they are\n"
    "/bugs — the open bugs of every project, by severity\n"
    "/digest — the last day in short\n"
    "/help — this text"
)
STALE: Final = timedelta(minutes=2)
# What waits and stops nothing: it is listed, and not counted as pressing.
NOT_PRESSING: Final = ("unrouted", "undecided", "review_cases")
# A run that waits for the administrator is told once when it begins to. While it still
# waits it is told again after these times, and then once a day: nothing works on a run
# that waits, and one message is easily missed.
STILL_WAITS: Final = (timedelta(hours=2), timedelta(hours=8), timedelta(hours=24))
# How often the bugs are looked at for a critical one that arrived.
BUGS_EVERY: Final = timedelta(minutes=1)
OUTCOMES: Final = {
    "applied": "done at once",
    "accepted": "accepted by you",
    "rejected": "rejected by you",
    "refused": "refused by the platform",
    "failed": "failed",
    "pending": "waiting for you",
}


class Transport(Protocol):
    async def send(
        self, chat_id: int, text: str, *, buttons: list[tuple[str, str]] | None = None
    ) -> None: ...

    async def answer_button(self, callback_id: str, text: str) -> None: ...

    async def clear_buttons(self, chat_id: int, message_id: int) -> None: ...


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def reminders_due(waited: timedelta) -> int:
    """How many reminders a run that has waited that long is owed: one after each time
    of :data:`STILL_WAITS`, then one for each further day."""
    due = sum(1 for after in STILL_WAITS if waited >= after)
    if due == len(STILL_WAITS):
        due += int((waited - STILL_WAITS[-1]) / timedelta(hours=24))
    return due


def _long(waited: timedelta) -> str:
    hours = int(waited.total_seconds() // 3600)
    if hours < 48:
        return _plural(hours, "hour", "hours")
    return _plural(hours // 24, "day", "days")


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


class ChatChannel:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        transport: Transport,
        *,
        administrator_id: int,
        conversation: Conversation,
        toolbox: Toolbox,
        runs: Runs,
        queues: Queues,
        console_url: str | None = None,
        digest_hour: int = 7,
    ) -> None:
        self.sessions = sessions
        self.transport = transport
        self.administrator_id = administrator_id
        self.conversation = conversation
        self.toolbox = toolbox
        self.runs = runs
        self.queues = queues
        self.console_url = console_url.rstrip("/") if console_url else None
        self.digest_hour = digest_hour
        # When the bugs were last looked at for a critical one that arrived.
        self._bugs_looked: datetime | None = None

    # --- what it remembers ---------------------------------------------------------------

    def remembered(self, key: str) -> str | None:
        with self.sessions() as session:
            state = session.get(ChatState, key)
            return state.value if state is not None else None

    def remember(self, key: str, value: str) -> None:
        with self.sessions.begin() as session:
            state = session.get(ChatState, key)
            if state is None:
                session.add(ChatState(key=key, value=value))
            else:
                state.value = value

    def since(self) -> datetime:
        """From when on things are reported. Set the first time the channel runs, so that
        nothing older is ever sent."""
        stored = self.remembered("since")
        if stored is None:
            stored = datetime.now(UTC).isoformat()
            self.remember("since", stored)
        return datetime.fromisoformat(stored)

    def _told(self, kind: str, ref: str) -> bool:
        """Record that something is being told. False when it was told before."""
        try:
            with self.sessions.begin() as session:
                # Looked up first: nearly everything was told before, and an insert that
                # fails each time fills the database's log.
                if session.scalar(
                    select(ChatDelivery.id)
                    .where(ChatDelivery.kind == kind, ChatDelivery.ref == ref[:120])
                    .limit(1)
                ):
                    return False
                session.add(ChatDelivery(kind=kind, ref=ref[:120]))
        except IntegrityError:
            return False
        return True

    def _link(self, path: str) -> str:
        return f"\n{self.console_url}/console/{path}" if self.console_url else ""

    # --- what the administrator sends ----------------------------------------------------

    async def handle(self, update: dict[str, Any]) -> None:
        """One update of the transport. Anything not from the administrator, in a private
        chat with the bot, is dropped without an answer."""
        button = update.get("callback_query")
        if isinstance(button, dict):
            await self._button(button)
            return
        message = update.get("message")
        if not isinstance(message, dict):
            return
        sender = (message.get("from") or {}).get("id")
        chat = message.get("chat") or {}
        if sender != self.administrator_id or chat.get("type") != "private":
            LOG.warning("chat_ignored", reason="not the administrator")
            return
        sent = message.get("date")
        if isinstance(sent, int) and datetime.fromtimestamp(sent, UTC) < self.since() - STALE:
            # Written before the channel existed here: not answered now, out of the blue.
            LOG.info("chat_ignored", reason="older than the channel")
            return
        text = str(message.get("text") or "").strip()
        if not text:
            await self.transport.send(self.administrator_id, "I can only read text.")
            return
        command = text.split()[0].split("@")[0].lower() if text.startswith("/") else None
        if command in ("/start", "/help"):
            await self.transport.send(self.administrator_id, HELP)
        elif command == "/status":
            await self.transport.send(self.administrator_id, self.status())
        elif command == "/inbox":
            await self._inbox()
        elif command == "/runs":
            await self.transport.send(self.administrator_id, self.latest_runs())
        elif command == "/queues":
            await self.transport.send(self.administrator_id, self.queue_summary())
        elif command == "/bugs":
            await self.transport.send(self.administrator_id, self.bugs())
        elif command == "/digest":
            await self.transport.send(self.administrator_id, self.digest(datetime.now(UTC)))
        elif command is not None:
            await self.transport.send(
                self.administrator_id, f"I do not know {command}. /help lists what I know."
            )
        else:
            try:
                self.conversation.post(text, channel="chat")
            except ProjectInvalid as error:
                await self.transport.send(self.administrator_id, str(error))

    async def _button(self, button: dict[str, Any]) -> None:
        sender = (button.get("from") or {}).get("id")
        callback_id = str(button.get("id") or "")
        if sender != self.administrator_id:
            LOG.warning("chat_ignored", reason="not the administrator")
            return
        kind, _, rest = str(button.get("data") or "").partition(":")
        action_id, _, answer = rest.partition(":")
        if kind != "act" or answer not in ("yes", "no"):
            await self.transport.answer_button(callback_id, "That button is no longer good.")
            return
        try:
            decided = self.toolbox.decide(UUID(action_id), accept=answer == "yes", via="chat")
            said = "Accepted." if decided["outcome"] == "accepted" else "Rejected."
            if decided.get("said"):
                said += " " + str(decided["said"])
        except ProjectConflict as error:
            said = str(error)
        except (ProjectNotFound, ValueError):
            said = "That is no longer there."
        await self.transport.answer_button(callback_id, said)
        shown = button.get("message") or {}
        if isinstance(shown.get("message_id"), int):
            await self.transport.clear_buttons(self.administrator_id, shown["message_id"])
        await self.transport.send(self.administrator_id, said)

    # --- what the platform answers itself ------------------------------------------------

    def status(self) -> str:
        with self.sessions() as session:
            running = session.scalars(
                select(SandboxRun)
                .where(SandboxRun.kind.in_(WORK_KINDS), SandboxRun.state.in_(("queued", "running")))
                .order_by(SandboxRun.created_at)
                .limit(10)
            ).all()
            lines = [f"- {run.title}" for run in running]
        waiting = self.toolbox.inbox_entries()
        urgent = [entry for entry in waiting if entry["kind"] not in NOT_PRESSING]
        parts = [
            f"**Running**: {_plural(len(lines), 'run', 'runs')} of work."
            if lines
            else "**Running**: nothing."
        ]
        parts += lines
        parts.append(
            f"**Waiting for you**: {_plural(len(urgent), 'thing', 'things')}. /inbox shows them."
            if urgent
            else "**Waiting for you**: nothing pressing."
        )
        active = [q for q in self.queues.listing()["items"] if q["state"] in ("running", "paused")]
        for queue in active[:5]:
            counts = queue["counts"]
            parts.append(
                f"Queue **{queue['name']}** ({queue['project']}): {queue['state']}, "
                f"{counts['done']} of {counts['total']} done."
            )
        return "\n".join(parts)

    def _entry(self, entry: dict[str, Any]) -> str:
        kind = entry["kind"]
        project = entry.get("project_name") or entry.get("project") or ""
        if kind == "run_waiting":
            return (
                f"A change is ready: **{entry.get('run')}**. Publish or discard it in the console."
            )
        if kind == "account_sign_in":
            return f"The account **{entry.get('account')}** needs a sign-in."
        if kind == "lane_still":
            return f"A lane of calls stands still: {entry.get('detail')}"
        if kind == "run_paused":
            held = f"The run **{entry.get('run')}** is held at the end of its step."
            return f"{held} {entry.get('detail')}"
        if kind == "supervisor_action":
            return f"The supervisor proposes: **{entry.get('summary')}**"
        if kind == "queue_proposed":
            return f"The supervisor proposed the queue **{entry.get('queue')}** for {project}."
        if kind == "queue_paused":
            why = entry.get("detail") or ""
            return f"The queue **{entry.get('queue')}** of {project} is paused. {why}"
        if kind == "sync_failed":
            return f"The issues of {project} could not be read from GitHub."
        if kind == "section_without_flow":
            waits = _plural(entry["count"], "item waits", "items wait")
            return f"{waits} in a section of {project} that has no flow."
        if kind == "review_cases":
            waits = _plural(entry["count"], "case waits", "cases wait")
            return f"{waits} for you under {str(entry.get('page')).capitalize()} of {project}."
        if kind == "unrouted":
            return f"{_plural(entry['count'], 'item', 'items')} of {project} without a section."
        return f"{_plural(entry['count'], 'item', 'items')} of {project} to decide on."

    async def _inbox(self) -> None:
        entries = self.toolbox.inbox_entries()
        if not entries:
            await self.transport.send(self.administrator_id, "Nothing is waiting for you.")
            return
        plain = [entry for entry in entries if entry["kind"] != "supervisor_action"]
        if plain:
            await self.transport.send(
                self.administrator_id,
                "\n".join(f"- {self._entry(entry)}" for entry in plain[:25]) + self._link("inbox"),
            )
        for entry in [e for e in entries if e["kind"] == "supervisor_action"][:10]:
            await self._propose(entry)

    async def _propose(self, entry: dict[str, Any]) -> None:
        text = f"The supervisor proposes: **{entry.get('summary')}**"
        if entry.get("reason"):
            text += f"\nWhy: {entry['reason']}"
        if entry.get("detail"):
            text += f"\n{entry['detail']}"
        action = entry["action_id"]
        await self.transport.send(
            self.administrator_id,
            text,
            buttons=[("Accept", f"act:{action}:yes"), ("Reject", f"act:{action}:no")],
        )

    def latest_runs(self) -> str:
        runs = self.runs.listing(limit=8)["items"]
        if not runs:
            return "Nothing has run yet."
        return "\n".join(
            f"- **{run['title']}**: {run['state']}"
            + (f" ({run['outcome']})" if run["outcome"] and run["outcome"] != run["state"] else "")
            for run in runs
        ) + self._link("runs")

    def queue_summary(self) -> str:
        queues = [q for q in self.queues.listing()["items"] if q["state"] != "finished"]
        if not queues:
            return "There is no queue under way."
        lines = []
        for queue in queues[:10]:
            counts = queue["counts"]
            line = (
                f"- **{queue['name']}** ({queue['project']}): {queue['state']}, "
                f"{counts['done']} of {counts['total']} done"
            )
            if counts["failed"]:
                line += f", {counts['failed']} failed"
            if queue["pause_reason"]:
                line += f". {queue['pause_reason']}"
            lines.append(line)
        return "\n".join(lines) + self._link("queues")

    def bugs(self) -> str:
        """The open bugs of every project, by severity. To report one, the administrator
        writes it to the supervisor, which shows what it understood before anything is
        created."""
        with self.sessions() as session:
            lines = [
                f"- **{project.name}**: {bug_numbers.said(numbers)}"
                + (f", {numbers['new']} new" if numbers["new"] else "")
                + (f", {numbers['in_progress']} in progress" if numbers["in_progress"] else "")
                + "."
                for project in bug_numbers._projects(session)
                if (numbers := bug_numbers.brief(session, project))["open"]
            ]
        told = "\n".join(["**Open bugs**", *lines]) if lines else "No bug is open."
        return told + "\nTo report one, write: Report a bug in <project>: what happens."

    def digest(self, now: datetime) -> str:
        """The last day in short: what ran, what the supervisor did, what waits."""
        since = now - timedelta(hours=24)
        with self.sessions() as session:
            runs = session.execute(
                select(SandboxRun.state, func.count())
                .where(SandboxRun.kind.in_(WORK_KINDS), SandboxRun.created_at > since)
                .group_by(SandboxRun.state)
            ).all()
            actions = session.execute(
                select(SupervisorAction.outcome, func.count())
                .where(SupervisorAction.created_at > since, SupervisorAction.outcome != "read")
                .group_by(SupervisorAction.outcome)
            ).all()
            turns = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(SandboxRun.kind == CONVERSATION, SandboxRun.created_at > since)
            )
            limited = session.scalars(
                select(ProviderAccount.name).where(
                    ProviderAccount.archived_at.is_(None),
                    ProviderAccount.state.in_(("limited", "sign_in_required", "signed_out")),
                )
            ).all()
        ran = {str(state): int(count) for state, count in runs}
        total = sum(ran.values())
        lines = ["**The last day**"]
        if total:
            detail = ", ".join(
                f"{count} {label}"
                for label, count in (
                    ("published or done", ran.get("succeeded", 0)),
                    ("waiting for your decision", ran.get("waiting", 0)),
                    ("failed", ran.get("failed", 0)),
                    ("stopped", ran.get("cancelled", 0)),
                    ("still running", ran.get("queued", 0) + ran.get("running", 0)),
                )
                if count
            )
            lines.append(f"Work: {_plural(total, 'run', 'runs')} started: {detail}.")
        else:
            lines.append("Work: no run was started.")
        did = {str(outcome): int(count) for outcome, count in actions}
        if did or turns:
            parts = [f"{count} {OUTCOMES.get(outcome, outcome)}" for outcome, count in did.items()]
            lines.append(
                f"Supervisor: {_plural(int(turns or 0), 'turn', 'turns')}"
                + (f"; actions: {', '.join(parts)}." if parts else "; no action.")
            )
        else:
            lines.append("Supervisor: not asked.")
        if limited:
            lines.append(f"Accounts that cannot work right now: {', '.join(limited)}.")
        # What waits in each project's planning, and what moved there since the day before.
        lines.extend(digest_lines(self.sessions))
        # What the checks that run by themselves asked, and what it cost.
        lines.extend(auto_checks.digest_lines(self.sessions, since))
        # What the runs of Organize and Coverage did by themselves, and the cases that
        # wait under each.
        lines.extend(organize_auto.digest_lines(self.sessions, since))
        # What changed of a service that is being replaced.
        lines.extend(service_follow.digest_lines(self.sessions, since))
        # The bugs that arrived and were fixed, and what is open.
        lines.extend(bug_numbers.digest_lines(self.sessions, since))
        # What the supervisor did by itself in the projects that let it.
        lines.extend(standing.digest_lines(self.sessions, since))
        # And what the platform did there by rule, with no model.
        lines.extend(by_rule.digest_lines(self.sessions, since))
        waiting = [
            entry for entry in self.toolbox.inbox_entries() if entry["kind"] not in NOT_PRESSING
        ]
        lines.append(
            f"Waiting for you: {_plural(len(waiting), 'thing', 'things')}. /inbox shows them."
            if waiting
            else "Nothing pressing waits for you."
        )
        return "\n".join(lines)

    # --- what the platform tells by itself -----------------------------------------------

    async def deliver(self, now: datetime | None = None) -> int:
        """Tell the administrator what is new since the last pass. Returns how many
        messages that was."""
        now = now or datetime.now(UTC)
        since = self.since()
        sent = 0
        for kind, ref, text, buttons in self._news(since):
            if not self._told(kind, ref):
                continue
            await self.transport.send(self.administrator_id, text, buttons=buttons)
            sent += 1
        for kind, ref, text in self._still_waiting(now):
            if not self._told(kind, ref):
                continue
            await self.transport.send(self.administrator_id, text)
            sent += 1
        # The digest: once on each day, at the first pass after its hour.
        if now.hour >= self.digest_hour and since < now - timedelta(hours=1):
            if self._told("digest", now.date().isoformat()):
                await self.transport.send(self.administrator_id, self.digest(now))
                sent += 1
        return sent

    def _critical_bugs(self, since: datetime) -> list[dict[str, Any]]:
        """The critical bugs that were not told yet. Looked for once a minute: issues
        are read from GitHub every few minutes, so nothing arrives sooner."""
        now = datetime.now(UTC)
        if self._bugs_looked is not None and now - self._bugs_looked < BUGS_EVERY:
            return []
        self._bugs_looked = now
        with self.sessions() as session:
            told = frozenset(
                session.scalars(select(ChatDelivery.ref).where(ChatDelivery.kind == "bug_critical"))
            )
        return bug_numbers.critical(self.sessions, since, told)

    def _still_waiting(self, now: datetime) -> list[tuple[str, str, str]]:
        """A reminder for each run that still waits for the administrator. Only the
        latest one a run is owed is sent: a channel that was off for a week says it once,
        not seven times."""
        told: list[tuple[str, str, str]] = []
        with self.sessions() as session:
            for run in session.scalars(
                select(SandboxRun)
                .where(SandboxRun.kind.in_(WORK_KINDS), SandboxRun.state == "waiting")
                .order_by(SandboxRun.updated_at)
                .limit(30)
            ):
                began = session.scalar(
                    select(func.max(RunEvent.created_at)).where(
                        RunEvent.run_id == run.id, RunEvent.kind == "waits"
                    )
                )
                waited = now - _aware(began or run.updated_at)
                due = reminders_due(waited)
                if due == 0:
                    continue
                told.append(
                    (
                        "run_waits",
                        f"{run.id}:{due}",
                        f"Still waiting for you, for {_long(waited)}: **{run.title}**. "
                        f"{run.detail or ''} Nothing works on it until you decide, and the "
                        "time counts toward how long it takes." + self._link(f"run?id={run.id}"),
                    )
                )
        return told

    def _news(self, since: datetime) -> list[tuple[str, str, str, list[tuple[str, str]] | None]]:
        news: list[tuple[str, str, str, list[tuple[str, str]] | None]] = []
        # A critical bug is told at once, each one once: one that a label on GitHub
        # calls critical and nobody gave a severity here.
        for bug in self._critical_bugs(since):
            known = f"#{bug['number']} " if bug["number"] else ""
            news.append(
                (
                    "bug_critical",
                    str(bug["id"]),
                    f"A critical bug in {bug['project_name']}: **{known}{bug['title']}**. It "
                    "is new: nobody gave it a severity here yet."
                    + (f"\n{bug['url']}" if bug["url"] else "")
                    + self._link(f"workspace/{bug['project']}/bugs"),
                    None,
                )
            )
        # A lane of calls that stands still is told once for each time it does.
        from engineering_control.models import calls as model_calls

        for entry in model_calls.still_inbox(self.sessions):
            news.append(
                (
                    "lane_still",
                    str(entry["ref"])[:120],
                    f"A lane of calls stands still: {entry['detail']}" + self._link("calls"),
                    None,
                )
            )
        with self.sessions() as session:
            # The supervisor's replies to what was written here, and turns of this channel
            # that could not be answered.
            chat_turns = select(SandboxRun.id).where(
                SandboxRun.kind == CONVERSATION,
                SandboxRun.created_at > since - timedelta(hours=1),
            )
            for message in session.scalars(
                select(SupervisorMessage)
                .where(
                    SupervisorMessage.created_at > since,
                    SupervisorMessage.role.in_(("supervisor", "platform")),
                    SupervisorMessage.run_id.in_(chat_turns),
                )
                .order_by(SupervisorMessage.created_at)
                .limit(50)
            ):
                run = session.get(SandboxRun, message.run_id)
                channel = (run.data or {}).get("channel") if run is not None else None
                data = (run.data or {}) if run is not None else {}
                if (
                    channel == "operations"
                    and data.get("standing")
                    and data.get("stuck")
                    and message.role == "supervisor"
                ):
                    # Queues that stood still through its turns: what it did about them,
                    # and what only the administrator can give, is told at once.
                    news.append(
                        (
                            "message",
                            str(message.id),
                            f"Queues of {data['standing']} stood still; the supervisor "
                            f"worked on them:\n{message.text}",
                            None,
                        )
                    )
                    continue
                if run is not None and channel == "operations" and (run.data or {}).get("standing"):
                    # A turn of the standing order: the day's digest sums those up.
                    continue
                if channel == "operations" and message.role == "supervisor":
                    # What the supervisor did about trouble it was asked to look at.
                    text = f"The supervisor looked at trouble with the work:\n{message.text}"
                    news.append(("message", str(message.id), text, None))
                elif channel == "chat":
                    news.append(("message", str(message.id), message.text, None))
            for action in session.scalars(
                select(SupervisorAction)
                .where(SupervisorAction.outcome == "pending", SupervisorAction.created_at > since)
                .order_by(SupervisorAction.created_at)
                .limit(20)
            ):
                text = f"The supervisor proposes: **{action.summary}**"
                if action.reason:
                    text += f"\nWhy: {action.reason}"
                if action.detail:
                    text += f"\n{action.detail}"
                news.append(
                    (
                        "action",
                        str(action.id),
                        text,
                        [("Accept", f"act:{action.id}:yes"), ("Reject", f"act:{action.id}:no")],
                    )
                )
            # A close of what waits under Connections and Organize is carried out after
            # it was accepted: what it did is told when it is done.
            for action in session.scalars(
                select(SupervisorAction)
                .where(
                    SupervisorAction.tool == "close_waiting_cases",
                    SupervisorAction.outcome.in_(("accepted", "failed")),
                    SupervisorAction.decided_at > since,
                )
                .order_by(SupervisorAction.decided_at.desc())
                .limit(20)
            ):
                did = dict(action.result or {})
                if action.outcome == "failed":
                    text = (
                        f"The close could not be carried out to its end ({action.detail}): "
                        f"{action.summary}"
                    )
                elif "applied" in did:
                    text = (
                        f"Done: {action.summary} {did['applied']} applied, {did['closed']} "
                        f"closed without a change, {did['set_aside']} set aside because "
                        "their records had changed"
                        + (
                            f"; {did['left']} still wait."
                            if did.get("left")
                            else "; nothing is left."
                        )
                    )
                else:
                    continue
                news.append(("close_done", str(action.id), text, None))
            for run in session.scalars(
                select(SandboxRun)
                .where(
                    SandboxRun.kind.in_(WORK_KINDS),
                    SandboxRun.state.in_(("waiting", "failed", "succeeded")),
                    SandboxRun.updated_at > since,
                )
                .order_by(SandboxRun.updated_at)
                .limit(30)
            ):
                if run.state == "succeeded":
                    # A delivery is merged by the platform once GitHub's checks are
                    # green, without a word: the administrator hears of it here. One
                    # that ended at a pull request they published themselves, they know.
                    if run.kind == DELIVER and run.outcome == "published":
                        continue
                    text = f"**{run.title}** has ended. {run.detail or ''}"
                    if (run.outcome or "") in ("findings", "proposed"):
                        text += " They wait in the backlog as proposed items."
                elif run.state == "waiting":
                    text = (
                        f"A change is ready: **{run.title}**. {run.detail or ''} Publishing "
                        "needs your password, so decide in the console."
                    )
                else:
                    text = f"A run failed: **{run.title}**. {run.detail or run.outcome or ''}"
                    again = self.runs._taking_up(session, run)
                    if again["can"]:
                        text += (
                            f" It can be taken up again at {again['at']}, with what its "
                            "steps made so far"
                            + (f", until {again['until'][11:16]} UTC" if again.get("until") else "")
                            + ": on its page, or tell me to."
                        )
                news.append(
                    (
                        "run",
                        f"{run.id}:{run.state}:{run.outcome or ''}"[:120],
                        text + self._link(f"run?id={run.id}"),
                        None,
                    )
                )
            # A pull request of the platform's that somebody merged on GitHub before its
            # checks were green: told once, whatever the run does next.
            for run in session.scalars(
                select(SandboxRun)
                .where(SandboxRun.kind.in_(WORK_KINDS), SandboxRun.updated_at > since)
                .order_by(SandboxRun.updated_at)
                .limit(60)
            ):
                pull = (run.data or {}).get("pull_request") or {}
                outside = pull.get("merged_outside") or {}
                if outside.get("checks") not in ("failed", "pending"):
                    continue
                names = ", ".join(str(name) for name in outside.get("red") or [])[:300]
                how = (
                    f"while checks of GitHub's were red: {names}"
                    if outside["checks"] == "failed"
                    else f"before GitHub's checks had finished: {names}"
                )
                who = f" by {outside['by']}" if outside.get("by") else ""
                news.append(
                    (
                        "merged_outside",
                        str(run.id),
                        f"Pull request #{pull.get('number')} of **{run.title}** was merged on "
                        f"GitHub{who}, not by the platform, {how}. What it holds is on "
                        f"{(run.data or {}).get('base_branch') or 'the branch'} now. The "
                        "platform merges a pull request itself once every check is green; "
                        "GitHub stops a merge by hand only where the branch requires its "
                        "checks." + self._link(f"run?id={run.id}"),
                        None,
                    )
                )
            for queue in session.scalars(
                select(WorkQueue)
                .where(WorkQueue.updated_at > since)
                .order_by(WorkQueue.updated_at)
                .limit(30)
            ):
                link = self._link(f"queue?id={queue.id}")
                if queue.state == "finished" and queue.finished_at is not None:
                    news.append(
                        (
                            "queue",
                            f"{queue.id}:finished:{_aware(queue.finished_at).isoformat()}",
                            f"The queue **{queue.name}** has finished." + link,
                            None,
                        )
                    )
                elif queue.state == "paused" and queue.pause_reason:
                    news.append(
                        (
                            "queue",
                            f"{queue.id}:paused:{_aware(queue.updated_at).isoformat()}",
                            f"The queue **{queue.name}** is paused. {queue.pause_reason}" + link,
                            None,
                        )
                    )
                elif queue.state == "draft" and queue.proposed_by == "supervisor":
                    news.append(
                        (
                            "queue",
                            f"{queue.id}:proposed",
                            f"The supervisor proposed the queue **{queue.name}**. "
                            f"{queue.reason or ''} Nothing runs until you start it." + link,
                            None,
                        )
                    )
            for batch in session.scalars(
                select(ModelBatch)
                .where(
                    ModelBatch.state.in_(("ended", "failed")),
                    ModelBatch.updated_at > since,
                    # One the administrator stopped with its run is no news to them.
                    ModelBatch.stopping.is_distinct_from("stopped"),
                )
                .order_by(ModelBatch.updated_at)
                .limit(30)
            ):
                run = session.get(SandboxRun, batch.run_id) if batch.run_id else None
                kind = API_BY_KEY.get(batch.provider)
                where = kind.name if kind is not None else batch.provider
                about = f" for **{run.title}**" if run is not None else ""
                if batch.state == "failed":
                    text = f"A batch at {where}{about} failed. {batch.detail or ''}"
                elif batch.stopping == "late":
                    text = f"A batch at {where}{about} was not answered in its time. " + (
                        batch.detail or ""
                    )
                else:
                    text = (
                        f"A batch at {where}{about} has ended: {batch.answered} of "
                        f"{batch.requests} questions answered. The run goes on."
                    )
                news.append(
                    (
                        "batch",
                        f"{batch.id}:{batch.state}",
                        text + (self._link(f"run?id={batch.run_id}") if batch.run_id else ""),
                        None,
                    )
                )
            for account in session.scalars(
                select(ProviderAccount).where(
                    ProviderAccount.archived_at.is_(None),
                    ProviderAccount.state == "sign_in_required",
                    ProviderAccount.checked_at > since,
                )
            ):
                news.append(
                    (
                        "account",
                        f"{account.id}:{account.credential_generation}",
                        f"The account **{account.name}** needs a new sign-in. "
                        f"{account.state_reason or ''}" + self._link("accounts"),
                        None,
                    )
                )
        return news
