"""Run one gate of `secret-scan.yml` with the range and the event GitHub gave the run.

The workflow passes no value of the event into a shell: this script reads the
event file and the variables GitHub sets for every step, checks each value it
uses against its pattern, and calls the gate's own `main` with a list of
arguments, so no text from a pull request, a comment or a branch name is read
by a shell, and no program is started that the reader cannot name.

    python3 scripts/ci_gates.py secrets|attribution|readme|branch-point|evidence|evidence-push
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import check_branch_point
import check_evidence
import check_no_ai_attribution
import check_readme_touched
import secret_patterns

SHA = re.compile(r"[0-9a-f]{40}")
ZERO = "0" * 40
BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")
GATES = {
    "secret_patterns.py": secret_patterns,
    "check_no_ai_attribution.py": check_no_ai_attribution,
    "check_readme_touched.py": check_readme_touched,
    "check_branch_point.py": check_branch_point,
    "check_evidence.py": check_evidence,
}


class Refused(Exception):
    """A value of the event is not of the form the gate needs."""


def _sha(value) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Refused(f"not a commit id: {value!r}")
    return value


def _event() -> tuple[str, dict, Path]:
    name = os.environ.get("GITHUB_EVENT_NAME", "")
    path = Path(os.environ.get("GITHUB_EVENT_PATH", ""))
    return name, json.loads(path.read_text(encoding="utf-8")), path


def _reachable(sha: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True).returncode == 0


def _branch(event: dict) -> str:
    default = event["repository"]["default_branch"]
    if not isinstance(default, str) or not BRANCH.fullmatch(default):
        raise Refused(f"not a branch name: {default!r}")
    return default


def _tip(branch: str) -> str:
    return _sha(subprocess.run(["git", "rev-parse", f"origin/{branch}"], capture_output=True, text=True,
                               check=True).stdout.strip())


def _start(name: str, event: dict) -> str | None:
    """Where the scan starts: the base of a pull request, the old tip of a push, else nowhere.

    A force push makes the old tip unreachable, so the range could not be resolved and the
    gate would refuse for a rebase rather than a credential; the scan then starts at the
    default branch, which scans more rather than less."""
    if name == "pull_request":
        start = _sha(event["pull_request"]["base"]["sha"])
    elif name == "push":
        start = _sha(event["before"])
    else:
        return None
    if start == ZERO or not _reachable(start):
        default = _branch(event)
        print(f"start commit {start} is unreachable; scanning from origin/{default} instead", flush=True)
        start = _tip(default)
    return start


def _run(script: str, *args: str) -> int:
    """The gate's `main`, which reads its arguments as its command line would give them."""
    sys.argv = [script, *args]
    return GATES[script].main()


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    gate = argv[0]
    name, event, path = _event()
    head = _sha(os.environ.get("GITHUB_SHA", ""))
    if gate in ("secrets", "attribution"):
        script = "secret_patterns.py" if gate == "secrets" else "check_no_ai_attribution.py"
        start = _start(name, event)
        args = ["--event-file", str(path)] + (["--git-range", f"{start}..{head}"] if start else [])
        return _run(script, *args)
    if gate in ("readme", "branch-point", "evidence"):
        if name != "pull_request":
            print(f"{gate}: only on a pull request", flush=True)
            return 0
        pull = event["pull_request"]
        base = _sha(pull["base"]["sha"])
        if gate == "readme":
            return _run("check_readme_touched.py", "--git-range", f"{base}..{head}", "--event-file", str(path))
        if gate == "branch-point":
            number = pull["number"]
            if type(number) is not int or number <= 0:
                raise Refused(f"not a pull request number: {number!r}")
            return _run("check_branch_point.py", "--pr-number", str(number))
        return _run("check_evidence.py", "--range", f"{base}..{_sha(pull['head']['sha'])}")
    if gate == "evidence-push":
        if (name != "push" or os.environ.get("GITHUB_REF") != f"refs/heads/{_branch(event)}"
                or _sha(event["before"]) == ZERO):
            print("evidence-push: only on a push to the default branch that has an old tip", flush=True)
            return 0
        return _run("check_evidence.py", "--range", f"{_sha(event['before'])}..{_sha(event['after'])}",
                    "--require-pull-request")
    print(f"unknown gate {gate!r}\n{__doc__}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as e:
        print(f"refused: {e}", file=sys.stderr)
        sys.exit(2)
