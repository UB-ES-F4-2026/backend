"""Publica els indicadors del runner al resum de GitHub Actions."""
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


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
    if coverage_path:
        print_coverage(Path(coverage_path[0]))


if __name__ == "__main__":
    main()
