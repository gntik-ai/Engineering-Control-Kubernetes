"""The processes the supervisor keeps to are records: steps in order, each with what it
needs and what it leaves."""

from engineering_control.supervisor import processes


def test_every_step_needs_only_what_is_given_or_left_before_it() -> None:
    assert processes.check() == []
    assert list(processes.PROCESSES) == ["make-queue", "fix-bug"]


def test_a_step_may_be_taken_only_with_what_it_needs() -> None:
    make = processes.MAKE_QUEUE
    # A queue is not made of issues nobody has typed or admitted.
    assert make.missing("make", {"request", "project", "issues"}) == ("admitted", "order")
    assert make.missing("make", {"admitted", "order"}) == ()
    assert make.step("start").by == processes.ADMINISTRATOR
    fix = processes.FIX_BUG
    assert fix.missing("confirm", {"deployed"}) == ("script",)
    # What is decided and not built yet says so: every step of this one is built. The
    # merge is the platform's, once all of GitHub's checks are green.
    assert [step.key for step in fix.steps if not step.built] == []
    assert fix.step("merge").by == processes.PLATFORM


def test_the_records_are_shown_as_data() -> None:
    shown = {process["key"]: process for process in processes.shown()}
    step = shown["make-queue"]["steps"][1]
    assert (step["key"], step["by"], step["needs"], step["leaves"]) == (
        "type",
        "platform",
        ["issues"],
        ["types"],
    )
    assert all(
        set(step) == {"key", "name", "by", "needs", "leaves", "about", "built"}
        for process in shown.values()
        for step in process["steps"]
    )
