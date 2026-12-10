"""The version lives in several places; they must agree (and match the tag
when releasing).

    python .github/scripts/check_versions.py [X.Y.Z]
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _one(path: str, pattern: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    found = re.findall(pattern, text, flags=re.MULTILINE)
    if len(found) != 1:
        sys.exit(f"{path}: expected exactly one match for {pattern!r}, found {len(found)}")
    return found[0]


def main() -> int:
    versions = {
        "backend/tifera/__init__.py": _one("backend/tifera/__init__.py",
                                           r'^__version__ = "([^"]+)"'),
        "Chart.yaml version": _one("deploy/helm/tifera/Chart.yaml", r"^version:\s*\"?([^\s\"]+)"),
        "Chart.yaml appVersion": _one("deploy/helm/tifera/Chart.yaml",
                                      r"^appVersion:\s*\"?([^\s\"]+)"),
        "deploy/tifera.yaml image": _one("deploy/tifera.yaml", r"^\s+image: tifera:(\S+)"),
        "deploy/tifera-airgap.sh": _one("deploy/tifera-airgap.sh", r'^DEFAULT_VERSION="([^"]+)"'),
        "README badge": _one("README.md", r"badge/version-([0-9][^-]*)-"),
    }
    expected = sys.argv[1] if len(sys.argv) > 1 else versions["backend/tifera/__init__.py"]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    stale = sorted(set(re.findall(r"tifera[-:](\d+\.\d+\.\d+)", readme)) - {expected})
    bad = {k: v for k, v in versions.items() if v != expected}
    if stale:
        bad["README commands"] = ", ".join(stale)
    if bad:
        for where, v in bad.items():
            print(f"version mismatch: {where} = {v}, expected {expected}")
        return 1
    print(f"versions consistent: {expected}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
