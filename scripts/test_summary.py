"""Publica els indicadors del runner al resum de GitHub Actions."""
import json
import os
import re
import sys
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from pathlib import Path

SUITES = {"Unitàries": "unit", "Integració": "integration", "Producció": "production"}


def print_coverage(path: Path) -> None:
    if not path.is_file():
        print("\nCobertura no disponible en aquesta execució.")
        return
    attrs = ET.parse(path).getroot().attrib
    metrics = [
        (label, int(attrs[f"{key}-covered"]), int(attrs[f"{key}-valid"]))
        for key, label in (("lines", "Línies"), ("branches", "Branques"))
    ]
    print("\n| Cobertura | Cobertes / total | Percentatge |\n|---|---:|---:|")
    for label, covered, total in metrics:
        percent = f"{100 * covered / total:.2f} %".replace(".", ",") if total else "—"
        print(f"| {label} | {covered} / {total} | {percent} |")
    print("\nInforme complet a l’artefacte `backend-unit-coverage` d’aquesta execució.")


def env_int(name: str) -> int | None:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else None


def read_coverage(path: Path) -> dict | None:
    if not path.is_file():
        return None
    attrs = ET.parse(path).getroot().attrib
    return {
        key: {"covered": int(attrs[f"{key}-covered"]), "total": int(attrs[f"{key}-valid"])}
        for key in ("lines", "branches")
    }


def write_metrics(target: str, suite_id: str, outcome: str, log: str, coverage_path: list[str]) -> None:
    runs = re.findall(r"^Ran (\d+) tests? in ([\d.]+)s\s*$", log, re.M)
    tests = dict.fromkeys(("total", "passed", "failed", "errors", "skipped", "todo"))
    seconds = None
    if runs:
        rows = re.findall(r"^(?:FAILED|OK) \(([^)]+)\)", log, re.M)
        counts = {
            key: sum(int(n) for row in rows for n in re.findall(rf"\b{key}=(\d+)", row))
            for key in ("failures", "errors", "skipped")
        }
        total = sum(int(count) for count, _ in runs)
        tests.update(
            total=total,
            passed=total - counts["failures"] - counts["errors"] - counts["skipped"],
            failed=counts["failures"],
            errors=counts["errors"],
            skipped=counts["skipped"],
        )
        seconds = round(sum(float(duration) for _, duration in runs), 3)
    server, repository = os.environ.get("GITHUB_SERVER_URL"), os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    metrics = {
        "schema": 1,
        "component": "backend",
        "suite": suite_id,
        "outcome": outcome if outcome in ("success", "failure", "skipped", "cancelled") else "unknown",
        "tests": tests,
        "duration_seconds": seconds,
        "coverage": read_coverage(Path(coverage_path[0])) if coverage_path else None,
        "run": {
            "id": run_id or None,
            "attempt": env_int("GITHUB_RUN_ATTEMPT"),
            "url": f"{server}/{repository}/actions/runs/{run_id}" if server and repository and run_id else None,
            "event": os.environ.get("GITHUB_EVENT_NAME") or None,
            "ref": os.environ.get("HEAD_REF") or None,
            "sha": os.environ.get("HEAD_SHA") or None,
            "pr": env_int("PR_NUMBER"),
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }
    Path(target).write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    suite, filename, *coverage_path = sys.argv[1:]
    outcome = os.environ["TEST_OUTCOME"]
    status = {"success": "Correcte", "failure": "Fallada", "skipped": "Omès", "cancelled": "Cancel·lat"}
    print(f"### Proves · {suite}\n\n**{status.get(outcome, 'Sense resultat')}**\n")
    path = Path(filename)
    log = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    runs = re.findall(r"^Ran (\d+) tests? in ([\d.]+)s\s*$", log, re.M)
    if runs:
        print(f"- Proves executades: {sum(int(count) for count, _ in runs)}")
        seconds = sum(float(duration) for _, duration in runs)
        print(f"- Temps de proves: {seconds:.2f} s".replace(".", ","))
        for key, label in (("failures", "Fallades"), ("errors", "Errors"), ("skipped", "Omeses")):
            totals = re.findall(r"^(?:FAILED|OK) \(([^)]+)\)", log, re.M)
            count = sum(int(n) for row in totals for n in re.findall(rf"\b{key}=(\d+)", row))
            if count:
                print(f"- {label}: {count}")
    else:
        print("No s’ha pogut obtenir el recompte de proves.")
    coverage = re.search(r"^TOTAL\s+[\d\s]+?([\d.]+%)\s*$", log, re.M)
    if coverage:
        print(f"- Cobertura total: {coverage[1]}")
    sys.stdout.flush()
    metrics_file = os.environ.get("METRICS_FILE")
    if metrics_file:
        try:
            write_metrics(metrics_file, SUITES.get(suite, suite), outcome, log, coverage_path)
        except Exception as error:
            print(f"No s’han pogut escriure les mètriques: {error}", file=sys.stderr)
    if coverage_path:
        print_coverage(Path(coverage_path[0]))


if __name__ == "__main__":
    main()
