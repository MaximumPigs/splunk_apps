"""Guards on .github/workflows/ci.yml.

The workflow cannot run offline, so these read its text, as
test_release_workflow.py does, and work out the concurrency group GitHub would.
"""
import re
from pathlib import Path

CI = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def _concurrency():
    """The workflow-level concurrency settings, by key."""
    blocks = re.findall(r"(?m)^concurrency:\n((?:[ ]+.*\n)+)", CI.read_text(encoding="utf-8"))
    assert len(blocks) == 1, blocks
    return dict(re.findall(r"(?m)^  ([\w-]+): (.+)$", blocks[0]))


def _term(source, github):
    """One operand: a github.<name> property, or its comparison with a text."""
    found = re.fullmatch(r"github\.(\w+)(?: == '([^']*)')?", source.strip())
    assert found, f"teach this test to read {source!r}"
    value = github[found[1]]
    return value if found[2] is None else value == found[2]


def _group(github):
    """The group a run gets. Python's and/or pick an operand as && and || do."""
    def evaluate(match):
        value = False
        for alternative in match[1].split("||"):
            value = True
            for term in alternative.split("&&"):
                value = value and _term(term, github)
            if value:
                break
        return str(value)

    return re.sub(r"\$\{\{(.*?)\}\}", evaluate, _concurrency()["group"])


def _run(event, ref, run_id):
    # The same sha throughout: main can be pushed back to a commit it had, and
    # that run compares a different range.
    return {"event_name": event, "ref": ref, "run_id": run_id, "sha": "a" * 40}


def test_every_push_to_main_has_its_own_group():
    # A run compares only its own push, so one that is cancelled, or replaced
    # while it waits, leaves the apps it would have vetted unvetted.
    first, second = (_group(_run("push", "refs/heads/main", n)) for n in ("101", "102"))
    assert first != second


def test_a_new_push_to_a_pull_request_cancels_the_run_before_it():
    first, second, other = (
        _group(_run("pull_request", f"refs/pull/{pull}/merge", n))
        for pull, n in ((7, "101"), (7, "102"), (8, "103")))
    assert first == second != other
    assert _concurrency()["cancel-in-progress"] == "true"


def test_a_run_started_by_hand_shares_its_branch_group():
    # Such a run vets every app, so the newer one loses nothing by replacing it.
    first, second = (
        _group(_run("workflow_dispatch", "refs/heads/main", n)) for n in ("101", "102"))
    assert first == second
