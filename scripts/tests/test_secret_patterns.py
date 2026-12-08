"""Tests for the split of the credential gate: the scan CI runs, and the local command around it."""

import ast
import importlib.util
import pathlib
import sys

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import secret_patterns  # noqa: E402


def load_local_command():
    spec = importlib.util.spec_from_file_location("check_no_secrets", SCRIPTS / "check_no_secrets.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def imported(path):
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_the_scan_ci_runs_reads_no_local_environment_file():
    # The workflow's closure follows every import, and the local file's Windows check runs
    # PowerShell text no reader of that closure accepts. So the scan never reaches it.
    text = (SCRIPTS / "secret_patterns.py").read_text(encoding="utf-8")
    assert "powershell" not in text.lower()
    assert "env-file" not in text and "env_file" not in text
    assert "check_no_secrets" not in imported(SCRIPTS / "secret_patterns.py")


def test_the_workflow_gate_runs_the_scan_and_not_the_local_command():
    names = imported(SCRIPTS / "ci_gates.py")
    assert "secret_patterns" in names
    assert "check_no_secrets" not in names


def test_the_local_command_passes_the_environment_values_to_the_scan(monkeypatch, tmp_path):
    local = load_local_command()
    seen = {}

    def scan(git_range, event_file, values=()):
        seen.update(git_range=git_range, event_file=event_file, values=list(values))
        return set()

    monkeypatch.setattr(local, "load_local_secrets", lambda path: [b"a-value-of-the-env-file"])
    monkeypatch.setattr(local.secret_patterns, "scan", scan)
    monkeypatch.setattr(sys, "argv", ["check_no_secrets.py", "--env-file", str(tmp_path / ".env"),
                                      "--git-range", "a..b"])
    assert local.main() == 0
    assert seen == {"git_range": "a..b", "event_file": None, "values": [b"a-value-of-the-env-file"]}


def test_a_local_file_that_cannot_be_read_is_exit_2(monkeypatch, tmp_path, capsys):
    local = load_local_command()

    def refuse(path):
        raise RuntimeError("the local environment file must have mode 0600")

    monkeypatch.setattr(local, "load_local_secrets", refuse)
    monkeypatch.setattr(sys, "argv", ["check_no_secrets.py", "--env-file", str(tmp_path / ".env")])
    assert local.main() == 2
    assert "secret check could not run" in capsys.readouterr().err


def test_the_report_names_each_finding_and_fails(capsys):
    assert secret_patterns.report({("abc1234", "x.txt", "GitHub token")}) == 1
    out = capsys.readouterr().out
    assert "SECRET CHECK FAILED" in out and "abc1234: x.txt: GitHub token" in out
    assert secret_patterns.report(set()) == 0
    assert "SECRET CHECK PASSED" in capsys.readouterr().out


def test_the_scan_finds_a_pattern_in_the_event_text(tmp_path):
    event = tmp_path / "event.json"
    event.write_text('{"comment": {"body": "ghp_' + "A" * 36 + '"}}', encoding="utf-8")
    assert ("event", "GitHub event text", "GitHub token") in secret_patterns.scan(None, event)
