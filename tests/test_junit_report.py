from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _run_reporter(report: Path, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--report",
            str(report),
            "--suite",
            "static",
            "--",
            *command,
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def test_run_command_records_passing_and_failing_results(tmp_path: Path) -> None:
    report = tmp_path / "static.xml"

    passing = _run_reporter(report, sys.executable, "-c", "print('ok')")
    failing_code = "import sys; print('broken'); sys.exit(3)"
    failing = _run_reporter(report, sys.executable, "-c", failing_code)

    assert passing.returncode == 0
    assert failing.returncode == 3
    root = ET.parse(report).getroot()
    cases = root.findall("testcase")
    assert root.get("tests") == "2"
    assert root.get("failures") == "1"
    assert cases[0].find("failure") is None
    failure = cases[1].find("failure")
    assert failure is not None
    assert "broken" in (failure.text or "")
    assert "status 3" in failure.get("message", "")


def test_run_command_records_unlaunchable_command(tmp_path: Path) -> None:
    report = tmp_path / "restart.xml"

    result = _run_reporter(report, str(tmp_path / "missing-command"))

    assert result.returncode == 127
    failure = ET.parse(report).getroot().find("testcase/failure")
    assert failure is not None
    assert "missing-command" in (failure.text or "")
