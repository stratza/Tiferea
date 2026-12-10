"""RBAC drift check: deploy/tifera.yaml, the rendered Helm chart and
incluster.REQUIRED_ACCESS must agree ("RBAC changes come in threes").

    PYTHONPATH=backend python .github/scripts/check_rbac.py deploy/tifera.yaml [chart.yaml]

chart.yaml is `helm template tifera deploy/helm/tifera -n tifera` with
default values. Exits non-zero on any difference.
"""

import sys

import yaml

from tifera.incluster import REQUIRED_ACCESS

# Granted on purpose but not self-checked at startup.
EXTRA_OK = {
    ("get", "metrics.k8s.io", "nodes", ""),
    ("list", "metrics.k8s.io", "nodes", ""),
    ("create", "authorization.k8s.io", "selfsubjectaccessreviews", ""),
    ("create", "authentication.k8s.io", "selfsubjectreviews", ""),
}


def _expand(rules) -> set[tuple]:
    out = set()
    for rule in rules or []:
        names = tuple(sorted(rule.get("resourceNames") or ()))
        for group in rule.get("apiGroups") or [""]:
            for res in rule.get("resources") or []:
                resource, _, sub = res.partition("/")
                for verb in rule.get("verbs") or []:
                    out.add((verb, group, resource, sub) + ((names,) if names else ()))
    return out


def _roles(path: str) -> tuple[set, set]:
    cluster, ns = set(), set()
    with open(path, encoding="utf-8") as fh:
        for doc in yaml.safe_load_all(fh):
            if not doc:
                continue
            if doc.get("kind") == "ClusterRole":
                cluster |= _expand(doc.get("rules"))
            elif doc.get("kind") == "Role":
                ns |= _expand(doc.get("rules"))
    if not cluster:
        sys.exit(f"{path}: no ClusterRole found")
    return cluster, ns


def _fmt(items) -> str:
    return "\n".join(f"    {' '.join(str(x) for x in it)}" for it in sorted(items))


def main() -> int:
    if len(sys.argv) not in (2, 3):
        print(__doc__)
        return 2
    failures = []
    manifest_cluster, manifest_ns = _roles(sys.argv[1])
    required = set(REQUIRED_ACCESS)

    if missing := required - manifest_cluster:
        failures.append(f"REQUIRED_ACCESS entries the manifest does not grant:\n{_fmt(missing)}")
    if extra := manifest_cluster - required - EXTRA_OK:
        failures.append("manifest grants permissions nothing self-checks (add them to "
                        f"REQUIRED_ACCESS or EXTRA_OK, or drop them):\n{_fmt(extra)}")

    if len(sys.argv) == 3:
        chart_cluster, chart_ns = _roles(sys.argv[2])
        if diff := manifest_cluster ^ chart_cluster:
            failures.append(f"ClusterRole differs between manifest and chart:\n{_fmt(diff)}")
        if diff := manifest_ns ^ chart_ns:
            failures.append(f"auth Role differs between manifest and chart:\n{_fmt(diff)}")

    for f in failures:
        print(f"RBAC drift: {f}\n")
    if not failures:
        print(f"RBAC consistent: {len(manifest_cluster)} ClusterRole permissions, "
              f"{len(manifest_ns)} auth Role permissions")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
