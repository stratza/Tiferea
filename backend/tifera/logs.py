"""Container log streaming.

Live-follow and previous-instance logs are read from the K8s API as a
blocking urllib3 response on a worker thread and handed to the console
WebSocket chunk by chunk. close() closes the response, which unblocks the
thread and ends the stream.
"""

import json
import logging
import re
import socket
import threading
from collections.abc import Callable

from kubernetes import client

log = logging.getLogger("tifera.logs")

_WAITING = re.compile(r"is waiting to start: (.+)$")


def _api_message(exc: BaseException) -> str:
    """The API server's own message from the JSON body; str(ApiException)
    is a multi-line dump with every response header."""
    try:
        message = json.loads(getattr(exc, "body", None) or "{}").get("message") or ""
    except (TypeError, ValueError, AttributeError):
        message = ""
    if message:
        return message
    text = str(getattr(exc, "reason", None) or exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__


def describe_log_error(exc: BaseException) -> str:
    """A sentence for the user from a failed log read. The kubelet answers
    400 for a container that has no log yet, so the message decides."""
    status = getattr(exc, "status", 0) or 0
    message = _api_message(exc)
    low = message.lower()
    if "previous terminated container" in low:
        return ("this container has not restarted, so there is no previous run to show; "
                "clear \"Previous\" to see the current log")
    if waiting := _WAITING.search(message):
        reason = waiting.group(1).strip()
        rlow = reason.lower()
        if "pull" in rlow or "image" in rlow:
            why = "its image cannot be pulled"
        elif "createcontainerconfigerror" in rlow:
            why = "a ConfigMap or Secret it needs is missing"
        elif "containercreating" in rlow or "podinitializing" in rlow:
            why = "it is still being created (often waiting for a volume or an init container)"
        else:
            why = f"it is waiting ({reason})"
        return (f"the container has not started yet: {why}. There is no log until it runs; "
                "its status and events say why")
    if "not valid for pod" in low:
        return f"that container does not exist in this pod ({message})"
    if "does not have a host assigned" in low:
        return ("the pod is still waiting for a node (Pending), so nothing has run yet; "
                "its events say why it cannot be scheduled")
    if status == 404 or ("not found" in low and "container" not in low):
        return ("the pod no longer exists - it may have been deleted or replaced by a new "
                "one; pick it again in the inventory")
    if status == 403:
        return "Kubernetes refused to show the log (TifEra's ServiceAccount needs pods/log here)"
    if "unable to retrieve container logs" in low or "failed to try resolving symlinks" in low:
        return ("the node no longer has this log: the container it belonged to was removed, "
                "and only recent runs are kept")
    if not isinstance(exc, client.ApiException):
        return f"cannot read the log: {message}"
    if status >= 500:
        return f"the node could not return the log ({message})"
    return f"Kubernetes: {message}"


# sink(chunk) per log chunk; sink(None) at end of stream.
Sink = Callable[[bytes | None], None]


class LogStream:
    def __init__(self, namespace: str, pod: str, container: str, *, sink: Sink,
                 follow: bool = True, tail_lines: int = 500,
                 previous: bool = False, timestamps: bool = False) -> None:
        self._sink = sink
        v1 = client.CoreV1Api()
        # Raises ApiException synchronously (container unknown, no previous
        # instance, RBAC) - the caller reports that to the console.
        self._resp = v1.read_namespaced_pod_log(
            pod, namespace, container=container, follow=follow,
            tail_lines=tail_lines, previous=previous, timestamps=timestamps,
            _preload_content=False)
        threading.Thread(target=self._pump, name=f"logs-{pod}-{container}",
                         daemon=True).start()

    def _pump(self) -> None:
        try:
            for chunk in self._resp.stream(amt=16384, decode_content=True):
                if chunk:
                    self._sink(chunk)
        except Exception as exc:  # noqa: BLE001 - includes our own close()
            log.debug("log stream ended: %s", exc)
        try:
            # The reader thread owns resp.close(); see close() below.
            self._resp.close()
        except Exception:  # noqa: BLE001
            pass
        self._sink(None)

    def close(self) -> None:
        """Abort the stream WITHOUT blocking the caller.

        Never call resp.close() here: it takes the BufferedReader lock the
        pump thread holds while blocked in read() on a quiet follow stream,
        deadlocking the caller (this froze the entire event loop once -
        liveness kill, pod restart). Shutting the socket down instead makes
        the blocked read return; the pump thread then closes the response.
        """
        try:
            self._resp.shutdown()          # urllib3 >= 2.3, made for this
            return
        except AttributeError:
            pass
        except Exception:  # noqa: BLE001
            return
        try:
            sock = self._resp.connection.sock
            if sock:
                sock.shutdown(socket.SHUT_RDWR)
        except Exception:  # noqa: BLE001
            pass
