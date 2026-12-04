"""Publica els indicadors del runner al resum de GitHub Actions."""
import os
import re
import sys
from pathlib import Path


def main() -> None:
    suite, filename = sys.argv[1:]
    outcome = os.environ["TEST_OUTCOME"]
    status = {"success": "Correcte", "failure": "Fallada", "skipped": "Omès", "cancelled": "Cancel·lat"}
    print(f"### Proves · {suite}\n\n**{status.get(outcome, 'Sense resultat')}**\n")
    path = Path(filename)
    log = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    runs = re.findall(r"^Ran (\d+) tests? in ([\d.]+)s\s*$", log, re.M)
    if runs:
        print(f"- Proves executades: {sum(int(count) for count, _ in runs)}")
        print(f"- Temps de proves: {sum(float(seconds) for _, seconds in runs):.2f} s")
        for key, label in (("failures", "Fallades"), ("errors", "Errors"), ("skipped", "Omeses")):
            totals = re.findall(r"^(?:FAILED|OK) \(([^)]+)\)", log, re.M)
            count = sum(int(n) for row in totals for n in re.findall(rf"\b{key}=(\d+)", row))
            if count:
                print(f"- {label}: {count}")
    else:
        print("El runner no ha informat del recompte de proves.")
    coverage = re.search(r"^TOTAL\s+[\d\s]+?([\d.]+%)\s*$", log, re.M)
    if coverage:
        print(f"- Cobertura total: {coverage[1]}")


if __name__ == "__main__":
    main()
