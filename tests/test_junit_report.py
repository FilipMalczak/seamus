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


def test_merge_reports_combines_batches_and_totals(tmp_path: Path) -> None:
    batch_0 = tmp_path / "batch0.xml"
    batch_1 = tmp_path / "batch1.xml"
    merged = tmp_path / "merged.xml"

    batch_0.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
  <testsuite name="pytest" errors="0" failures="1" skipped="0" tests="2" time="1.500">
    <testcase classname="tests.a" name="test_pass" time="0.500" />
    <testcase classname="tests.a" name="test_fail" time="1.000">
      <failure message="boom" />
    </testcase>
  </testsuite>
</testsuites>
""",
        encoding="utf-8",
    )
    batch_1.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<testsuites name="pytest tests">
  <testsuite name="pytest" errors="1" failures="0" skipped="1" tests="2" time="0.250">
    <testcase classname="tests.b" name="test_skip" time="0.000"><skipped /></testcase>
    <testcase classname="tests.b" name="test_err" time="0.250"><error message="err" /></testcase>
  </testsuite>
</testsuites>
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--merge",
            str(batch_0),
            str(batch_1),
            "--report",
            str(merged),
            "--suite",
            "pytest",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    root = ET.parse(merged).getroot()
    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("name") == "pytest"
    assert suite.get("tests") == "4"
    assert suite.get("failures") == "1"
    assert suite.get("errors") == "1"
    assert suite.get("skipped") == "1"
    assert suite.get("time") == "1.750"
    assert [c.get("name") for c in suite.findall("testcase")] == [
        "test_pass",
        "test_fail",
        "test_skip",
        "test_err",
    ]


def test_merge_reports_succeeds_when_inputs_are_missing_or_empty(tmp_path: Path) -> None:
    empty = tmp_path / "empty.xml"
    empty.touch()
    merged = tmp_path / "merged.xml"
    result = subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--merge",
            str(tmp_path / "missing.xml"),
            str(empty),
            "--report",
            str(merged),
            "--suite",
            "pytest",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    root = ET.parse(merged).getroot()
    assert root.tag == "testsuites"
    suite = root.find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "0"
    assert suite.findall("testcase") == []


def test_merge_reports_skips_malformed_input_and_keeps_valid_cases(tmp_path: Path) -> None:
    malformed = tmp_path / "malformed.xml"
    malformed.write_text("<testsuites><broken>", encoding="utf-8")
    valid = tmp_path / "valid.xml"
    valid.write_text(
        """<testsuites><testsuite name="pytest" tests="1" failures="1">
  <testcase classname="tests.valid" name="test_failure" time="0.25">
    <failure message="expected failure" />
  </testcase>
</testsuite></testsuites>""",
        encoding="utf-8",
    )
    merged = tmp_path / "merged.xml"

    result = subprocess.run(
        [
            sys.executable,
            "scripts/junit_report.py",
            "--merge",
            str(malformed),
            str(valid),
            "--report",
            str(merged),
            "--suite",
            "pytest",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "Warning: skipping malformed JUnit report" in result.stderr
    assert str(malformed) in result.stderr
    suite = ET.parse(merged).getroot().find("testsuite")
    assert suite is not None
    assert suite.get("tests") == "1"
    assert suite.get("failures") == "1"
    assert suite.get("time") == "0.250"
    assert [case.get("name") for case in suite.findall("testcase")] == ["test_failure"]
