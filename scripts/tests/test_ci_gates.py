"""Tests for scripts/ci_gates.py: each gate gets only checked values, and no text of the event."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ci_gates  # noqa: E402

BASE = "1" * 40
HEAD = "2" * 40
TIP = "3" * 40
MERGE = "4" * 40


@pytest.fixture
def world(tmp_path, monkeypatch):
    """An event file, the variables GitHub sets, and the gates recorded rather than run."""
    calls = []
    state = {"reachable": True}
    monkeypatch.setattr(ci_gates, "_run", lambda script, *args: calls.append((script, *args)) or 0)
    monkeypatch.setattr(ci_gates, "_reachable", lambda sha: state["reachable"])
    monkeypatch.setattr(ci_gates, "_tip", lambda branch: TIP)

    def event(name, body, ref="refs/heads/master"):
        path = tmp_path / "event.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        monkeypatch.setenv("GITHUB_EVENT_NAME", name)
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
        monkeypatch.setenv("GITHUB_SHA", MERGE)
        monkeypatch.setenv("GITHUB_REF", ref)
        return str(path)

    return calls, state, event


def pull(**changes):
    body = {"pull_request": {"number": 7, "title": "$(planted-title)", "base": {"sha": BASE},
                             "head": {"sha": HEAD}},
            "repository": {"default_branch": "master"}}
    body["pull_request"].update(changes)
    return body


def push(before=BASE, default="master"):
    return {"before": before, "after": HEAD, "repository": {"default_branch": default}}


class TestTheScanRange:
    def test_a_pull_request_scans_from_its_base_to_the_run_commit(self, world):
        calls, _, event = world
        path = event("pull_request", pull())
        assert ci_gates.main(["secrets"]) == 0
        assert calls == [("secret_patterns.py", "--event-file", path, "--git-range", f"{BASE}..{MERGE}")]

    def test_a_pull_request_update_still_scans_from_its_base(self, world):
        calls, _, event = world
        event("pull_request", {**pull(), "before": TIP})
        assert ci_gates.main(["secrets"]) == 0
        assert calls[0][-1] == f"{BASE}..{MERGE}"

    def test_a_push_scans_from_the_old_tip(self, world):
        calls, _, event = world
        path = event("push", push())
        assert ci_gates.main(["attribution"]) == 0
        assert calls == [("check_no_ai_attribution.py", "--event-file", path, "--git-range", f"{BASE}..{MERGE}")]

    def test_an_unreachable_old_tip_scans_from_the_default_branch(self, world):
        calls, state, event = world
        state["reachable"] = False
        event("push", push())
        assert ci_gates.main(["secrets"]) == 0
        assert calls[0][-1] == f"{TIP}..{MERGE}"

    def test_a_new_branch_scans_from_the_default_branch(self, world):
        calls, _, event = world
        event("push", push(before="0" * 40))
        assert ci_gates.main(["secrets"]) == 0
        assert calls[0][-1] == f"{TIP}..{MERGE}"

    def test_a_comment_scans_only_the_event(self, world):
        calls, _, event = world
        path = event("issue_comment", {"comment": {"body": "hello"}})
        assert ci_gates.main(["secrets"]) == 0
        assert calls == [("secret_patterns.py", "--event-file", path)]


class TestValuesThatAreNotOfTheirForm:
    def test_a_base_that_is_not_a_commit_id_is_refused(self, world):
        calls, _, event = world
        event("pull_request", pull(base={"sha": "main; rm -rf /"}))
        with pytest.raises(ci_gates.Refused):
            ci_gates.main(["secrets"])
        assert calls == []

    def test_a_commit_id_must_be_forty_lower_case_hex_characters_in_text(self, world):
        calls, _, event = world
        for before in ("A" * 40, "1" * 39, "1" * 40 + "x", int("1" * 40)):
            event("push", push(before=before))
            with pytest.raises(ci_gates.Refused):
                ci_gates.main(["secrets"])
        assert calls == []

    def test_a_run_commit_that_is_not_a_commit_id_is_refused(self, world, monkeypatch):
        calls, _, event = world
        event("push", push())
        monkeypatch.setenv("GITHUB_SHA", "HEAD")
        with pytest.raises(ci_gates.Refused):
            ci_gates.main(["attribution"])
        assert calls == []

    def test_each_pull_request_gate_checks_the_commits_it_passes(self, world):
        calls, _, event = world
        for gate in ("readme", "evidence"):
            event("pull_request", pull(base={"sha": "main"}))
            with pytest.raises(ci_gates.Refused):
                ci_gates.main([gate])
        event("pull_request", pull(head={"sha": "feature"}))
        with pytest.raises(ci_gates.Refused):
            ci_gates.main(["evidence"])
        assert calls == []

    def test_a_default_branch_with_shell_text_is_refused(self, world):
        calls, state, event = world
        state["reachable"] = False
        event("push", push(default="master$(id)"))
        with pytest.raises(ci_gates.Refused):
            ci_gates.main(["secrets"])
        assert calls == []

    def test_a_pull_request_number_that_is_not_a_whole_number_is_refused(self, world):
        calls, _, event = world
        for number in ("7; id", True, -1, 0, 7.0):
            event("pull_request", pull(number=number))
            with pytest.raises(ci_gates.Refused):
                ci_gates.main(["branch-point"])
        assert calls == []

    def test_no_text_of_the_event_reaches_an_argument(self, world):
        calls, _, event = world
        event("pull_request", pull())
        for gate in ("secrets", "attribution", "readme", "branch-point", "evidence"):
            assert ci_gates.main([gate]) == 0
        assert not any("planted" in arg for call in calls for arg in call)


class TestThePullRequestGates:
    def test_each_gets_its_range_or_its_number(self, world):
        calls, _, event = world
        path = event("pull_request", pull())
        for gate in ("readme", "branch-point", "evidence"):
            assert ci_gates.main([gate]) == 0
        assert calls == [
            ("check_readme_touched.py", "--git-range", f"{BASE}..{MERGE}", "--event-file", path),
            ("check_branch_point.py", "--pr-number", "7"),
            ("check_evidence.py", "--range", f"{BASE}..{HEAD}"),
        ]

    def test_they_pass_without_running_on_any_other_event(self, world):
        calls, _, event = world
        event("push", push())
        for gate in ("readme", "branch-point", "evidence"):
            assert ci_gates.main([gate]) == 0
        assert calls == []


class TestEvidencePushedToTheDefaultBranch:
    def test_a_push_to_the_default_branch_is_checked(self, world):
        calls, _, event = world
        event("push", push())
        assert ci_gates.main(["evidence-push"]) == 0
        assert calls == [("check_evidence.py", "--range", f"{BASE}..{HEAD}", "--require-pull-request")]

    def test_a_push_to_another_branch_or_a_new_branch_is_not(self, world):
        calls, _, event = world
        event("push", push(), ref="refs/heads/feature")
        assert ci_gates.main(["evidence-push"]) == 0
        event("push", push(before="0" * 40))
        assert ci_gates.main(["evidence-push"]) == 0
        assert calls == []

    def test_a_pull_request_event_is_not_and_does_not_fail(self, world):
        calls, _, event = world
        event("pull_request", pull())
        assert ci_gates.main(["evidence-push"]) == 0
        assert calls == []


class TestTheCommandLine:
    def test_an_unknown_gate_or_no_gate_is_a_usage_error(self, world):
        calls, _, event = world
        event("push", push())
        assert ci_gates.main(["deploy"]) == 2
        assert ci_gates.main([]) == 2
        assert ci_gates.main(["secrets", "attribution"]) == 2
        assert calls == []


class TestTheDefaultBranchTip:
    def test_the_tip_git_prints_must_be_a_commit_id(self, monkeypatch):
        printed = {"out": TIP + "\n"}
        seen = []

        def run(args, **kwargs):
            seen.append(args)
            return ci_gates.subprocess.CompletedProcess(args, 0, stdout=printed["out"], stderr="")

        monkeypatch.setattr(ci_gates.subprocess, "run", run)
        assert ci_gates._tip("master") == TIP
        assert seen == [["git", "rev-parse", "origin/master"]]
        printed["out"] = "fatal: ambiguous argument\n"
        with pytest.raises(ci_gates.Refused):
            ci_gates._tip("master")
