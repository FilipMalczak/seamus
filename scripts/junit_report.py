"""Run one command and append its result to a JUnit XML suite report."""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path


def normalize_node_report(report: Path, suite: str) -> None:
    """Wrap Node's direct test cases in the JUnit suite expected by report consumers."""
    root = ET.parse(report).getroot()
    if root.tag != "testsuites":
        raise ValueError(f"Report {report} is not in Node's JUnit format")

    cases = list(root.iter("testcase"))
    normalized = ET.Element("testsuite", {"name": suite})
    for child in list(root):
        normalized.append(child)

    failures = sum(case.find("failure") is not None for case in cases)
    errors = sum(case.find("error") is not None for case in cases)
    skipped = sum(case.find("skipped") is not None for case in cases)
    normalized.set("tests", str(len(cases)))
    normalized.set("failures", str(failures))
    normalized.set("errors", str(errors))
    normalized.set("skipped", str(skipped))
    normalized.set("time", f"{sum(float(case.get('time', '0')) for case in cases):.3f}")
    ET.indent(normalized)
    xml = ET.tostring(normalized, encoding="unicode", xml_declaration=True)
    report.write_text(xml + "\n", encoding="utf-8")


def run_command(
    report: Path,
    suite: str,
    command: list[str],
    restart_scenarios: bool = False,
) -> int:
    """Execute a command and append its outcome to a JUnit XML report."""
    report.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        returncode = result.returncode
        output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    except OSError as error:
        returncode = 127
        output = str(error)
    duration = time.monotonic() - started
    if output:
        print(output, file=sys.stderr if returncode else sys.stdout)

    root = _command_report_root(report, suite)
    if restart_scenarios:
        scenarios_passed = _append_restart_scenarios(root, output, returncode, duration)
        if returncode == 0 and not scenarios_passed:
            returncode = 1
    else:
        _append_command_result(root, suite, command, output, returncode, duration)

    cases = list(root.findall("testcase"))
    root.set("tests", str(len(cases)))
    root.set("failures", str(sum(case.find("failure") is not None for case in cases)))
    root.set("errors", "0")
    root.set("skipped", str(sum(case.find("skipped") is not None for case in cases)))
    root.set("time", f"{sum(float(case.get('time', '0')) for case in cases):.3f}")
    root.set("hostname", socket.gethostname())
    root.set("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S"))
    ET.indent(root)
    xml = ET.tostring(root, encoding="unicode", xml_declaration=True)
    report.write_text(xml + "\n", encoding="utf-8")
    return returncode


def _command_report_root(report: Path, suite: str) -> ET.Element:
    if report.exists() and report.stat().st_size:
        root = ET.parse(report).getroot()
        if root.tag != "testsuite" or root.get("name") != suite:
            raise ValueError(f"Report {report} does not contain the {suite!r} suite")
        return root
    return ET.Element("testsuite", {"name": suite})


def _append_command_result(
    root: ET.Element,
    suite: str,
    command: list[str],
    output: str,
    returncode: int,
    duration: float,
) -> None:
    case = ET.SubElement(
        root,
        "testcase",
        {"classname": suite, "name": " ".join(command), "time": f"{duration:.3f}"},
    )
    if returncode:
        failure = ET.SubElement(
            case, "failure", {"message": f"Command exited with status {returncode}"}
        )
        failure.text = output or "No command output was captured."


def _append_restart_scenarios(
    root: ET.Element, output: str, returncode: int, duration: float
) -> bool:
    planned: list[str] = []
    completed: set[str] = set()
    started: set[str] = set()
    for line in output.splitlines():
        if line.startswith("## JUNIT-PLAN:"):
            planned.append(line.removeprefix("## JUNIT-PLAN:").strip())
        elif line.startswith("## JUNIT-START:"):
            started.add(line.removeprefix("## JUNIT-START:").strip())
        elif line.startswith("## JUNIT-PASS:"):
            completed.add(line.removeprefix("## JUNIT-PASS:").strip())

    elapsed = duration / max(len(planned), 1)
    for name in planned:
        passed = name in completed
        case = ET.SubElement(
            root,
            "testcase",
            {"classname": "restart", "name": name, "time": f"{elapsed:.3f}"},
        )
        if passed:
            continue
        if name in started:
            failure = ET.SubElement(
                case,
                "failure",
                {"message": "Restartability scenario did not complete successfully"},
            )
            failure.text = output or "No scenario completion marker was captured."
        else:
            skipped = ET.SubElement(
                case, "skipped", {"message": "Scenario was not reached before suite failure"}
            )
            skipped.text = ""

    if returncode and not started:
        _append_command_result(
            root, "restart", ["restart suite setup"], output, returncode, duration
        )
    return bool(planned) and all(name in completed for name in planned)


def merge_reports(report: Path, suite: str, inputs: list[Path]) -> int:
    """Merge multiple JUnit XML batch reports into a single JUnit XML file."""
    report.parent.mkdir(parents=True, exist_ok=True)
    cases: list[ET.Element] = []
    for path in sorted(inputs):
        if not path.exists() or path.stat().st_size == 0:
            continue
        try:
            src_root = ET.parse(path).getroot()
        except ET.ParseError as error:
            print(f"Warning: skipping malformed JUnit report {path}: {error}", file=sys.stderr)
            continue
        cases.extend(src_root.iter("testcase"))

    testsuite = ET.Element("testsuite", {"name": suite})
    for case in cases:
        testsuite.append(case)

    failures = sum(case.find("failure") is not None for case in cases)
    errors = sum(case.find("error") is not None for case in cases)
    skipped = sum(case.find("skipped") is not None for case in cases)
    total_time = sum(float(case.get("time", "0")) for case in cases)

    testsuite.set("tests", str(len(cases)))
    testsuite.set("failures", str(failures))
    testsuite.set("errors", str(errors))
    testsuite.set("skipped", str(skipped))
    testsuite.set("time", f"{total_time:.3f}")
    testsuite.set("hostname", socket.gethostname())
    testsuite.set("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S"))

    wrapper = ET.Element("testsuites", {"name": f"{suite} tests"})
    wrapper.append(testsuite)
    ET.indent(wrapper)
    xml = ET.tostring(wrapper, encoding="unicode", xml_declaration=True)
    report.write_text(xml + "\n", encoding="utf-8")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--normalize-node", action="store_true")
    parser.add_argument("--restart-scenarios", action="store_true")
    parser.add_argument("--merge", nargs="*", type=Path, metavar="INPUT")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.normalize_node:
        normalize_node_report(args.report, args.suite)
        return 0
    if args.merge is not None:
        return merge_reports(args.report, args.suite, args.merge)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    return run_command(args.report, args.suite, command, restart_scenarios=args.restart_scenarios)


if __name__ == "__main__":
    sys.exit(main())
