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


def run_command(report: Path, suite: str, command: list[str]) -> int:
    """Execute a command and append its outcome to a JUnit XML report."""
    report.parent.mkdir(parents=True, exist_ok=True)
    if report.exists() and report.stat().st_size:
        root = ET.parse(report).getroot()
        if root.tag != "testsuite" or root.get("name") != suite:
            raise ValueError(f"Report {report} does not contain the {suite!r} suite")
    else:
        root = ET.Element("testsuite", {"name": suite})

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

    case_attributes = {
        "classname": suite,
        "name": " ".join(command),
        "time": f"{duration:.3f}",
    }
    case = ET.SubElement(root, "testcase", case_attributes)
    if returncode:
        failure_attributes = {"message": f"Command exited with status {returncode}"}
        failure = ET.SubElement(case, "failure", failure_attributes)
        failure.text = output or "No command output was captured."

    cases = list(root.findall("testcase"))
    root.set("tests", str(len(cases)))
    root.set("failures", str(sum(case.find("failure") is not None for case in cases)))
    root.set("errors", "0")
    root.set("skipped", "0")
    root.set("time", f"{sum(float(case.get('time', '0')) for case in cases):.3f}")
    root.set("hostname", socket.gethostname())
    root.set("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S"))
    ET.indent(root)
    xml = ET.tostring(root, encoding="unicode", xml_declaration=True)
    report.write_text(xml + "\n", encoding="utf-8")
    return returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--suite", required=True)
    parser.add_argument("--normalize-node", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.normalize_node:
        normalize_node_report(args.report, args.suite)
        return 0
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    return run_command(args.report, args.suite, command)


if __name__ == "__main__":
    sys.exit(main())
