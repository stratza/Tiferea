"""Node shell: a root shell on a node, for admins, off by default.

Like `kubectl debug node/x` with nsenter: a short-lived privileged pod with
the host's PID/network/IPC namespaces is scheduled onto the node, and the
terminal execs `nsenter -t 1 ...` in it - a shell in the host's own mount,
UTS, IPC, network and PID namespaces.

The pods live in TifEra's own namespace and run as TifEra's ServiceAccount
(no token mounted): app._protected_pod treats them as TifEra's own pods, so
every exec/file route on them is admin-only, exactly like the console pod
itself. That namespace must admit privileged pods (no Pod Security
"baseline"/"restricted" enforcement) when the feature is on.

A reaper deletes node-shell pods nobody has a terminal on (after a short
grace) and any older than MAX_AGE. It also runs with the feature off: a
privileged pod left from before (a restart, or the feature just turned off)
must not live on until its activeDeadlineSeconds.
"""

import hashlib
import logging
import secrets
import threading
import time
from datetime import UTC, datetime

from kubernetes import client

from . import config as cfg
from . import incluster
from .presence import presence, target_key

log = logging.getLogger("tifera.nodeshell")

PREFIX = "tifera-node-shell-"
LABEL = "tifera.io/node-shell"
CONTAINER = "shell"
MAX_AGE_SECONDS = 4 * 3600
IDLE_GRACE_SECONDS = 300
START_TIMEOUT = 90
COMMAND = ("nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--",
           "sh", "-c", "if command -v bash >/dev/null 2>&1; then exec bash -l; else exec sh -l; fi")


class NodeShellError(RuntimeError):
    pass


def is_node_shell(namespace: str, pod: str) -> bool:
    return namespace == cfg.NAMESPACE and pod.startswith(PREFIX)


def pod_manifest(node: str, user: str, service_account: str, image: str) -> dict:
    digest = hashlib.sha256(node.encode()).hexdigest()[:8]
    name = f"{PREFIX}{digest}-{secrets.token_hex(3)}"
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "namespace": cfg.NAMESPACE,
                     "labels": {LABEL: "true", "app.kubernetes.io/managed-by": "tifera"},
                     "annotations": {"tifera.io/node": node, "tifera.io/requested-by": user}},
        "spec": {
            "nodeName": node,
            "hostPID": True, "hostNetwork": True, "hostIPC": True,
            "serviceAccountName": service_account,
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "activeDeadlineSeconds": MAX_AGE_SECONDS,
            "terminationGracePeriodSeconds": 0,
            "tolerations": [{"operator": "Exists"}],
            "containers": [{
                "name": CONTAINER, "image": image,
                "command": ["sleep", str(MAX_AGE_SECONDS)],
                "stdin": True, "tty": True,
                "securityContext": {"privileged": True},
                "resources": {"requests": {"cpu": "10m", "memory": "16Mi"},
                              "limits": {"memory": "256Mi"}},
            }],
        },
    }


def create(node: str, user: str) -> dict:
    """Start a node-shell pod and wait until it runs. Blocking."""
    if not cfg.NODE_SHELL:
        raise NodeShellError("node shell is disabled (Helm nodeShell.enabled)")
    own = incluster.own_service_account()
    if own is None:
        raise NodeShellError("cannot determine TifEra's own ServiceAccount")
    v1 = client.CoreV1Api()
    body = pod_manifest(node, user, own[1], cfg.NODE_SHELL_IMAGE)
    try:
        v1.create_namespaced_pod(cfg.NAMESPACE, body)
    except client.ApiException as exc:
        if exc.status == 403:
            raise NodeShellError("TifEra may not create pods in its namespace - enable Helm "
                                 "nodeShell.enabled (it adds the Role), or the namespace's "
                                 "Pod Security level refuses privileged pods") from exc
        raise
    name = body["metadata"]["name"]
    deadline = time.monotonic() + START_TIMEOUT
    while time.monotonic() < deadline:
        pod = v1.read_namespaced_pod(name, cfg.NAMESPACE)
        phase = pod.status.phase
        if phase == "Running":
            log.info("node shell %s on %s started for %s", name, node, user)
            return {"namespace": cfg.NAMESPACE, "pod": name, "container": CONTAINER}
        if phase in ("Failed", "Succeeded"):
            break
        waiting = next((s.state.waiting for s in pod.status.container_statuses or ()
                        if s.state and s.state.waiting and s.state.waiting.reason
                        in ("ErrImagePull", "ImagePullBackOff", "CreateContainerError")), None)
        if waiting:
            _delete(v1, name)
            raise NodeShellError(f"node shell pod cannot start: {waiting.reason} "
                                 f"{waiting.message or ''}".strip())
        time.sleep(1)
    _delete(v1, name)
    raise NodeShellError(f"node shell pod did not start within {START_TIMEOUT}s")


def _delete(v1, name: str) -> bool:
    """False if the pod could not be deleted (it is gone otherwise)."""
    try:
        v1.delete_namespaced_pod(name, cfg.NAMESPACE, grace_period_seconds=0)
    except client.ApiException as exc:
        if exc.status != 404:
            log.warning("could not delete node shell pod %s: %s", name, exc.reason)
            return False
    return True


def stale(pod_age: float, has_session: bool, enabled: bool = True) -> bool:
    if not enabled:
        return True             # feature off: no node shell may remain
    return pod_age > MAX_AGE_SECONDS or (not has_session and pod_age > IDLE_GRACE_SECONDS)


class Reaper:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._warned: set[str] = set()

    def start(self) -> None:
        threading.Thread(target=self._run, name="nodeshell-reaper", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(60):
            try:
                self.sweep()
            except Exception:   # an unsupervised daemon must not die
                log.exception("node shell reaper pass failed")

    def sweep(self) -> None:
        v1 = client.CoreV1Api()
        now = datetime.now(UTC)
        for pod in v1.list_namespaced_pod(cfg.NAMESPACE, label_selector=f"{LABEL}=true").items:
            name = pod.metadata.name
            created = pod.metadata.creation_timestamp
            age = (now - created).total_seconds() if created else 0
            active = bool(presence.sessions_for(target_key(cfg.NAMESPACE, name, CONTAINER)))
            if not stale(age, active, cfg.NODE_SHELL):
                continue
            log.info("removing node shell pod %s (age %ds, %s)", name, age,
                     "node shell is off" if not cfg.NODE_SHELL
                     else "in use" if active else "no open terminal")
            if not _delete(v1, name) and name not in self._warned:
                # Without the node-shell Role TifEra cannot delete it: say how, once.
                self._warned.add(name)
                log.warning("node shell pod %s is still running; delete it with: "
                            "kubectl -n %s delete pod %s", name, cfg.NAMESPACE, name)


reaper = Reaper()
