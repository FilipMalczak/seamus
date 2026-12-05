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


def test_normalize_node_report_nests_cases_and_sets_suite_totals(tmp_path: Path) -> None:
    report = tmp_path / "ui.xml"
    report.write_text(
        """<?xml version="1.0"?>
<testsuites>
  <testcase name="passed" time="0.2" />
  <testcase name="failed" time="0.3"><failure message="assertion failed" /></testcase>
  <testcase name="skipped" time="0"><skipped /></testcase>
</testsuites>
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--report",
            str(report),
            "--suite",
            "ui",
            "--normalize-node",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    root = ET.parse(report).getroot()
    assert root.tag == "testsuite"
    assert root.get("name") == "ui"
    assert root.get("tests") == "3"
    assert root.get("failures") == "1"
    assert root.get("skipped") == "1"
    assert len(root.findall("testcase")) == 3
    assert root.find("testcase/failure") is not None
    assert root.find("testcase/skipped") is not None


def test_restart_scenarios_are_reported_individually(tmp_path: Path) -> None:
    report = tmp_path / "restart.xml"
    scenarios = ["backend-recovery", "vault-unseal", "sandbox-recreation"]
    output = "\n".join(
        [
            *(f"## JUNIT-PLAN:{name}" for name in scenarios),
            "## JUNIT-START:backend-recovery",
            "## JUNIT-PASS:backend-recovery",
            "## JUNIT-START:vault-unseal",
        ]
    )
    command = [sys.executable, "-c", f"print({output!r}); raise SystemExit(1)"]
    result = subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--report",
            str(report),
            "--suite",
            "restart",
            "--restart-scenarios",
            "--",
            *command,
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    root = ET.parse(report).getroot()
    cases = root.findall("testcase")
    assert [case.get("name") for case in cases] == scenarios
    assert root.get("tests") == "3"
    assert root.get("failures") == "1"
    assert root.get("skipped") == "1"
    assert cases[0].find("failure") is None
    assert cases[1].find("failure") is not None
    assert cases[2].find("skipped") is not None


def test_run_command_records_unlaunchable_command(tmp_path: Path) -> None:
    report = tmp_path / "restart.xml"

    result = _run_reporter(report, str(tmp_path / "missing-command"))

    assert result.returncode == 127
    failure = ET.parse(report).getroot().find("testcase/failure")
    assert failure is not None
    assert "missing-command" in (failure.text or "")
