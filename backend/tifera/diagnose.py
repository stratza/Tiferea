"""Why is this pod unhealthy? Rule-based diagnosis of one pod.

Pure functions over the pod as Kubernetes JSON (camelCase, as
ApiClient.sanitize_for_serialization returns it) and the pod's events (as
app._collect_events returns them). Each finding names a stable `code`,
which runbooks use as a tag ("runbooks for OOMKilled").

Termination messages are written by the application and may contain
anything; they are only included when the caller says the reader may see
them (operators, not viewers).
"""

import re
from datetime import UTC, datetime

CRITICAL, WARNING, INFO = "critical", "warning", "info"
_ORDER = {CRITICAL: 0, WARNING: 1, INFO: 2}

STUCK_TERMINATING_SECONDS = 300
LONG_PENDING_SECONDS = 120
MANY_RESTARTS = 5

# Exit codes worth explaining (128 + n = killed by signal n).
EXIT_HINTS = {
    1: "the application exited with a generic error - read its last log lines",
    2: "misuse of a shell builtin or bad command-line arguments",
    126: "the command exists but is not executable (permissions or wrong architecture)",
    127: "the command was not found in the image - check command/args and the image",
    128: "invalid exit argument",
    134: "aborted (SIGABRT) - usually an assertion or a fatal runtime error",
    137: "killed with SIGKILL - out of memory, or killed after failing its liveness probe",
    139: "segmentation fault (SIGSEGV)",
    143: "terminated with SIGTERM - stopped from outside, e.g. during a rollout or eviction",
}

_SCHEDULING_HINTS = (
    (r"Insufficient (cpu|memory|ephemeral-storage|[\w./-]+)",
     "no node has enough free {0} for the pod's requests - lower the requests or add capacity"),
    (r"untolerated taint|had taint",
     "the free nodes carry taints the pod does not tolerate - add a toleration or use other nodes"),
    (r"didn't match Pod's node affinity|node\(s\) didn't match node selector",
     "no node matches the pod's nodeSelector/affinity - check the labels it asks for"),
    (r"unbound immediate PersistentVolumeClaims|persistentvolumeclaim .* not found",
     "a PersistentVolumeClaim the pod uses is not bound - check the PVC and its StorageClass"),
    (r"didn't match pod anti-affinity|didn't satisfy existing pods anti-affinity",
     "pod anti-affinity rules leave no eligible node - relax them or add nodes"),
    (r"Too many pods", "the nodes are at their pod limit"),
    (r"volume node affinity conflict",
     "the pod's volume lives in a zone where no eligible node runs"),
)


def _f(code, severity, title, detail="", hint="", container=None) -> dict:
    out = {"code": code, "severity": severity, "title": title, "detail": detail, "hint": hint}
    if container:
        out["container"] = container
    return out


def _age(ts: str | None, now: datetime) -> float | None:
    if not ts:
        return None
    try:
        when = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (now - when).total_seconds()


def _exit_detail(term: dict, messages: bool) -> str:
    bits = []
    if term.get("exitCode") is not None:
        bits.append(f"exit code {term['exitCode']}")
    if term.get("reason"):
        bits.append(term["reason"])
    if term.get("signal"):
        bits.append(f"signal {term['signal']}")
    text = ", ".join(bits)
    msg = (term.get("message") or "").strip()
    if messages and msg:
        text += f": {msg[:500]}"
    return text


def _limit(pod: dict, container: str, resource: str) -> str | None:
    for c in (pod.get("spec") or {}).get("containers") or ():
        if c.get("name") == container:
            return ((c.get("resources") or {}).get("limits") or {}).get(resource)
    return None


def _scheduling_hint(message: str) -> str:
    for pattern, hint in _SCHEDULING_HINTS:
        m = re.search(pattern, message)
        if m:
            return hint.format(*(m.groups() or ("",)))
    return "read the scheduler message above; kubectl describe node shows free capacity"


def _container(pod: dict, s: dict, init: bool, messages: bool, now: datetime,
               phase: str) -> list[dict]:
    name = s.get("name", "?")
    label = f"init container {name}" if init else name
    state = s.get("state") or {}
    last = (s.get("lastState") or {}).get("terminated") or {}
    waiting = state.get("waiting") or {}
    term = state.get("terminated") or {}
    reason = waiting.get("reason", "")
    wmsg = (waiting.get("message") or "").strip()
    out = []

    oom = (term.get("reason") == "OOMKilled") or (last.get("reason") == "OOMKilled")
    if oom:
        limit = _limit(pod, name, "memory")
        out.append(_f("OOMKilled", CRITICAL, f"{label} was killed for running out of memory",
                      f"memory limit {limit}" if limit else "no memory limit set - the node ran out",
                      "raise the memory limit, or find what grows (heap, caches, leaks)"
                      if limit else "set a memory limit and request so the scheduler can plan",
                      name))

    if reason in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName", "ErrImageNeverPull"):
        low = wmsg.lower()
        if "unauthorized" in low or "denied" in low or "authentication" in low:
            hint = "the registry refused the credentials - check imagePullSecrets"
        elif "not found" in low or "manifest unknown" in low:
            hint = "the image or tag does not exist - check the name and tag"
        elif reason == "InvalidImageName":
            hint = "the image reference is malformed"
        else:
            hint = "check the image name, the tag, registry reachability and imagePullSecrets"
        out.append(_f("ImagePull", CRITICAL, f"{label} cannot pull its image",
                      wmsg or reason, hint, name))
    elif reason == "CrashLoopBackOff":
        detail = _exit_detail(last, messages) if last else ""
        code = last.get("exitCode")
        hint = EXIT_HINTS.get(code, "read the previous container's logs (Logs → previous)")
        if not oom:
            out.append(_f("CrashLoop", CRITICAL, f"{label} keeps crashing",
                          f"last run ended with {detail}" if detail else "", hint, name))
    elif reason == "CreateContainerConfigError":
        hint = "a ConfigMap, Secret or key the container references is missing"
        out.append(_f("ConfigError", CRITICAL, f"{label} cannot be created", wmsg or reason,
                      hint, name))
    elif reason in ("CreateContainerError", "RunContainerError", "PreCreateHookError",
                    "PostStartHookError"):
        out.append(_f("StartError", CRITICAL, f"{label} fails to start", wmsg or reason,
                      "the runtime could not start the command - check command, args, "
                      "mounts and securityContext", name))

    if term and not init and term.get("exitCode") not in (0, None) and not oom \
            and phase not in ("Succeeded",) and reason != "CrashLoopBackOff":
        code = term.get("exitCode")
        out.append(_f("Exited", CRITICAL, f"{label} exited", _exit_detail(term, messages),
                      EXIT_HINTS.get(code, "read the container's last log lines"), name))

    if init and term.get("exitCode") != 0:
        running = state.get("running")
        started = _age((running or {}).get("startedAt"), now) if running else None
        if term and term.get("exitCode") is not None:
            out.append(_f("InitFailed", CRITICAL, f"{label} failed",
                          _exit_detail(term, messages), "the main containers wait until every "
                          "init container succeeds - read its logs", name))
        elif started is not None and started > LONG_PENDING_SECONDS:
            out.append(_f("InitStuck", WARNING, f"{label} has been running for "
                          f"{int(started // 60)} min", "the pod starts only after it finishes",
                          "it is usually waiting for a dependency (database, service, migration)",
                          name))

    restarts = s.get("restartCount") or 0
    if not init and restarts >= MANY_RESTARTS and "running" in state \
            and reason != "CrashLoopBackOff" and not oom:
        detail = f"last exit: {_exit_detail(last, messages)}" if last else ""
        out.append(_f("Restarts", WARNING, f"{label} restarted {restarts} times", detail,
                      EXIT_HINTS.get(last.get("exitCode"), "compare the restart times with "
                                                           "the events and previous logs"),
                      name))
    return out


def diagnose(pod: dict, events: list[dict], messages: bool = True,
             now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(UTC)
    meta = pod.get("metadata") or {}
    status = pod.get("status") or {}
    phase = status.get("phase") or "Unknown"
    findings: list[dict] = []

    deleting = _age(meta.get("deletionTimestamp"), now)
    if deleting is not None and deleting > STUCK_TERMINATING_SECONDS:
        fin = meta.get("finalizers") or []
        findings.append(_f("StuckTerminating", WARNING,
                           f"terminating for {int(deleting // 60)} min",
                           f"finalizers: {', '.join(fin)}" if fin else
                           "no finalizers - the node may be unreachable",
                           "a controller must remove its finalizer; if the node is gone, "
                           "force-delete the pod"))

    if status.get("reason") == "Evicted":
        findings.append(_f("Evicted", WARNING, "the pod was evicted",
                           (status.get("message") or "").strip(),
                           "the node ran short of memory or disk - check the node's pressure "
                           "conditions and the pod's requests"))
    if status.get("reason") == "NodeLost" or phase == "Unknown":
        findings.append(_f("NodeLost", CRITICAL, "the pod's node stopped reporting",
                           status.get("message") or "", "check the node's status"))

    conditions = {c.get("type"): c for c in status.get("conditions") or ()}
    sched = conditions.get("PodScheduled") or {}
    if sched.get("status") == "False":
        msg = (sched.get("message") or "").strip()
        findings.append(_f("Unschedulable", CRITICAL, "no node can run this pod", msg,
                           _scheduling_hint(msg)))

    for s in status.get("initContainerStatuses") or ():
        findings += _container(pod, s, True, messages, now, phase)
    for s in status.get("containerStatuses") or ():
        findings += _container(pod, s, False, messages, now, phase)

    seen_probe = set()
    for e in events:
        reason, msg = e.get("reason", ""), (e.get("message") or "").strip()
        if reason == "Unhealthy":
            kind = "liveness" if "Liveness" in msg else "readiness" if "Readiness" in msg \
                else "startup" if "Startup" in msg else "health"
            if kind in seen_probe:
                continue
            seen_probe.add(kind)
            hint = ("failing liveness probes restart the container - check the probe's path, "
                    "port and initialDelaySeconds" if kind == "liveness" else
                    "the pod gets no Service traffic while this probe fails")
            findings.append(_f("ProbeFailing", WARNING if kind != "liveness" else CRITICAL,
                               f"{kind} probe failing ({e.get('count', 1)} times)", msg, hint))
        elif reason in ("FailedMount", "FailedAttachVolume") and "Mount" not in seen_probe:
            seen_probe.add("Mount")
            findings.append(_f("MountFailed", CRITICAL, "a volume cannot be mounted", msg,
                               "check that the PVC, ConfigMap or Secret exists and that the "
                               "volume can attach to this node"))
        elif reason == "FailedCreatePodSandBox" and "Sandbox" not in seen_probe:
            seen_probe.add("Sandbox")
            findings.append(_f("SandboxFailed", CRITICAL, "the pod sandbox cannot be created",
                               msg, "usually the CNI (pod networking) on the node - check the "
                                    "network plugin's pods there"))

    ready = conditions.get("Ready") or {}
    created = _age(meta.get("creationTimestamp"), now)
    if phase == "Running" and ready.get("status") == "False" \
            and not any(f["code"] in ("ProbeFailing", "CrashLoop", "OOMKilled", "Exited")
                        for f in findings):
        not_ready = [s.get("name") for s in status.get("containerStatuses") or ()
                     if not s.get("ready")]
        findings.append(_f("NotReady", WARNING, "running but not ready",
                           f"not ready: {', '.join(not_ready)}" if not_ready else "",
                           "its readiness probe has not passed yet"))
    if phase == "Pending" and not findings and created is not None \
            and created > LONG_PENDING_SECONDS:
        findings.append(_f("LongPending", WARNING, f"pending for {int(created // 60)} min", "",
                           "check the events below for what it waits on"))

    findings.sort(key=lambda f: _ORDER[f["severity"]])
    return findings
