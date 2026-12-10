"""Who else manages this object? Detects GitOps controllers and Helm from
the labels/annotations they stamp, so the console can warn before an edit
that the next sync or upgrade would silently revert."""

_ARGO_TRACKING = "argocd.argoproj.io/tracking-id"
_ARGO_INSTANCE = "argocd.argoproj.io/instance"

_HINTS = {
    "Argo CD": "Argo CD syncs this object from Git: an edit here is reported as drift and "
               "reverted by the next sync (or at once with self-heal). Change the source instead.",
    "Flux": "Flux reconciles this object from its source: an edit here is reverted at the next "
            "reconciliation. Change the source instead.",
    "Helm": "Helm owns this object: the next helm upgrade overwrites an edit made here. "
            "Change the chart values instead.",
}


def managed_by(obj: dict) -> dict | None:
    meta = obj.get("metadata") or {}
    labels = meta.get("labels") or {}
    ann = meta.get("annotations") or {}

    def found(tool: str, name: str, source: str) -> dict:
        return {"tool": tool, "name": name, "source": source, "hint": _HINTS.get(
            tool, f"{tool} manages this object and may revert an edit made here.")}

    if tid := ann.get(_ARGO_TRACKING):
        return found("Argo CD", tid.split(":", 1)[0], f"application {tid.split(':', 1)[0]}")
    if inst := labels.get(_ARGO_INSTANCE):
        return found("Argo CD", inst, f"application {inst}")
    for kind in ("kustomize", "helm"):
        if name := labels.get(f"{kind}.toolkit.fluxcd.io/name"):
            ns = labels.get(f"{kind}.toolkit.fluxcd.io/namespace", "")
            what = "Kustomization" if kind == "kustomize" else "HelmRelease"
            return found("Flux", name, f"{what} {ns + '/' if ns else ''}{name}")
    if rel := ann.get("meta.helm.sh/release-name"):
        ns = ann.get("meta.helm.sh/release-namespace", "")
        return found("Helm", rel, f"release {ns + '/' if ns else ''}{rel}")
    tool = labels.get("app.kubernetes.io/managed-by", "")
    if tool.lower() == "helm":
        rel = labels.get("app.kubernetes.io/instance", "")
        return found("Helm", rel, f"release {rel}" if rel else "a Helm release")
    if tool and tool.lower() not in ("kubectl", "tifera"):
        return found(tool, "", f"managed-by label {tool!r}")
    return None
