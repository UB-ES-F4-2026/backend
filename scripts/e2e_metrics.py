"""Publica els indicadors de les proves E2E (Playwright) al resum de GitHub Actions."""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

MAX_CASES = 300
MAX_STEPS = 40
MAX_TITLE = 200


def env_int(name: str) -> int | None:
    value = os.environ.get(name, "")
    return int(value) if value.isdigit() else None


def clip(text) -> str:
    text = re.sub(r"(?:\x1b|\^\[)\[[0-9;]*m", "", str(text or ""))
    return text if len(text) <= MAX_TITLE else text[:MAX_TITLE - 1] + "…"


def seconds(milliseconds) -> float:
    try:
        return round(float(milliseconds) / 1000, 3)
    except (TypeError, ValueError):
        return 0.0


def load_report(path: Path) -> dict | None:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        return report if isinstance(report, dict) else None
    except (OSError, ValueError):
        return None


def case_status(results: list[dict]) -> str:
    """flaky: algun intent ha fallat i l'últim ha passat; failed: l'últim ha fallat o ha exhaurit el temps."""
    if not results:
        return "skipped"
    last = results[-1].get("status")
    if last == "skipped":
        return "skipped"
    if last == "passed":
        return "flaky" if any(r.get("status") != "passed" for r in results[:-1]) else "passed"
    return "failed"


def collect_cases(suite: dict, path: list[str], found: list[dict]) -> None:
    """Recorre les suites imbricades (fitxer → describe → spec → test) i recull un cas per test."""
    for spec in suite.get("specs", []):
        for test in spec.get("tests", []):
            results = test.get("results") or []
            last = results[-1] if results else {}
            steps = [
                {
                    "title": clip(step.get("title")),
                    "status": "failed" if step.get("error") else "passed",
                    "duration_seconds": seconds(step.get("duration")),
                }
                for step in last.get("steps", [])
                if step.get("category") in (None, "test.step")
            ][:MAX_STEPS]
            found.append({
                "title": clip(" › ".join(path + [spec.get("title", "")])),
                "file": clip(spec.get("file") or suite.get("file")),
                "status": case_status(results),
                "duration_seconds": seconds(last.get("duration")),
                "steps": steps,
            })
    for child in suite.get("suites", []):
        # El primer nivell és el fitxer: el seu títol no és un describe.
        child_path = path if not path and child.get("file") == child.get("title") else path + [child.get("title", "")]
        collect_cases(child, child_path, found)


def summarize(report: dict | None) -> tuple[dict, float | None, list[dict]]:
    tests = {key: None for key in ("total", "passed", "failed", "errors", "skipped", "todo", "flaky")}
    if report is None:
        return tests, None, []
    cases: list[dict] = []
    for suite in report.get("suites", []):
        collect_cases(suite, [], cases)
    # Si tots els casos pengen del mateix describe, aquest prefix no aporta res al lector.
    prefixes = {case["title"].split(" › ", 1)[0] for case in cases if " › " in case["title"]}
    if len(cases) > 1 and len(prefixes) == 1 and all(" › " in case["title"] for case in cases):
        for case in cases:
            case["title"] = case["title"].split(" › ", 1)[1]
    stats = report.get("stats")
    if isinstance(stats, dict) and "expected" in stats:
        expected, failed, flaky, skipped = (int(stats.get(key) or 0)
                                            for key in ("expected", "unexpected", "flaky", "skipped"))
        duration = seconds(stats.get("duration"))
    else:
        expected, failed, flaky, skipped = (sum(1 for case in cases if case["status"] == status)
                                            for status in ("passed", "failed", "flaky", "skipped"))
        duration = round(sum(case["duration_seconds"] for case in cases), 3)
    tests.update({"total": expected + failed + flaky + skipped, "passed": expected + flaky, "failed": failed,
                  "skipped": skipped, "flaky": flaky})
    return tests, duration, cases


def write_metrics(metrics_file: str, tests: dict, duration: float | None, cases: list[dict]) -> None:
    """Escriu el JSON estructurat (contracte `schema` 1, ampliat per a E2E) que consumeix la pàgina de mètriques."""
    outcome = os.environ.get("TEST_OUTCOME", "")
    server, repository, run_id = (os.environ.get(name) for name in
                                  ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    metrics = {
        "schema": 1,
        "component": "backend",
        "suite": "e2e",
        "outcome": outcome if outcome in ("success", "failure", "skipped", "cancelled") else "unknown",
        "tests": tests,
        "duration_seconds": duration,
        "coverage": None,
        "cases": cases[:MAX_CASES],
        "report_url": os.environ.get("REPORT_URL") or None,
        "paired_ref": os.environ.get("PAIRED_REF") or None,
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
    Path(metrics_file).write_text(json.dumps(metrics, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> None:
    filename = sys.argv[1] if len(sys.argv) > 1 else "playwright-report/results.json"
    outcome = os.environ.get("TEST_OUTCOME", "")
    status = {"success": "Correcte", "failure": "Fallada", "skipped": "Omès", "cancelled": "Cancel·lat"}
    print(f"### Proves · E2E\n\n**{status.get(outcome, 'Sense resultat')}**\n")
    tests, duration, cases = summarize(load_report(Path(filename)))
    if tests["total"] is None:
        print("No s'ha pogut obtenir el recompte de proves.")
    else:
        labels = (("passed", "Superades"), ("failed", "Fallades"), ("flaky", "Inestables"), ("skipped", "Omeses"))
        for key, label in labels:
            print(f"- {label}: {tests[key]}")
        if duration is not None:
            print(f"- Durada: {duration:.1f} s".replace(".", ","))
        failed = [case for case in cases if case["status"] == "failed"]
        if failed:
            print("\nFluxos fallits:\n")
            for case in failed:
                broken = next((step["title"] for step in case["steps"] if step["status"] == "failed"), None)
                print(f"- {case['title']}" + (f" (criteri fallit: {broken})" if broken else ""))
    metrics_file = os.environ.get("METRICS_FILE")
    if metrics_file:
        sys.stdout.flush()
        try:
            write_metrics(metrics_file, tests, duration, cases)
        except Exception as error:  # el JSON és accessori: mai ha de trencar el resum
            print(f"No s'han pogut escriure les mètriques: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
