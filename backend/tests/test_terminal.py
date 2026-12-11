"""Terminal session ownership, per-user caps and the replay buffer bound
(no exec stream: sessions are built around a dummy socket and never pumped)."""

import pytest

from tifera import config as cfg
from tifera import terminal
from tifera.terminal import Session, SessionLimit, SessionManager


class DummyWs:
    def __init__(self):
        self.stdin = []
        self.channels = []

    def write_stdin(self, data):
        self.stdin.append(data)

    def write_channel(self, channel, data):
        self.channels.append((channel, data))

    def close(self):
        pass


def _session(owner: str, mgr: SessionManager) -> Session:
    s = Session(DummyWs(), namespace="ns", pod="p", container="c", shell="sh",
                owner=owner, client_id=f"browser-of-{owner}", client_ip="10.0.0.1")
    with mgr._lock:
        mgr._sessions[s.id] = s
    return s


def test_reattach_and_join_are_bound_to_the_user_not_the_browser_id():
    mgr = SessionManager()
    s = _session("alice", mgr)
    assert mgr.get(s.id, "alice") is s
    # knowing the session ID (it is broadcast in presence) is not enough
    assert mgr.get(s.id, "mallory") is None
    assert mgr.get_joinable(s.id, "mallory") is None
    s.shared = True
    assert mgr.get_joinable(s.id, "mallory") is s     # only while shared
    assert mgr.get(s.id, "mallory") is None           # and never as "reattach"


def test_per_user_session_cap(monkeypatch):
    monkeypatch.setattr(cfg, "MAX_SESSIONS_PER_USER", 2)
    mgr = SessionManager()
    _session("alice", mgr)
    _session("alice", mgr)
    _session("bob", mgr)
    with pytest.raises(SessionLimit):
        mgr.create("ns", "p", "c", owner="alice", client_id="x", client_ip="")


def test_replay_buffer_is_bounded_in_bytes(monkeypatch):
    monkeypatch.setattr(cfg, "REPLAY_BYTES", 1000)
    s = _session("alice", SessionManager())
    for _ in range(50):
        s._remember(b"x" * 300)
    assert s.replay_size() <= 1000
    s._remember(b"y" * 5000)          # one huge chunk keeps only its tail
    assert s.replay_size() == 1000
    assert b"".join(s._buffer) == b"y" * 1000


def test_stdin_and_resize_are_binary():
    s = _session("alice", SessionManager())
    s.write_stdin(bytearray("é".encode()))
    assert s._ws.stdin == ["é".encode()]          # bytes, not a re-decoded str
    s.resize(100000, 0)
    channel, payload = s._ws.channels[-1]
    assert channel == terminal.RESIZE_CHANNEL
    assert isinstance(payload, bytes)
    assert b'"Width": 1000' in payload and b'"Height": 1' in payload   # clamped


def test_exec_errors_read_as_sentences():
    from kubernetes.client import ApiException

    from tifera.terminal import describe_exec_error

    def handshake(status, message):
        exc = ApiException(status=0, reason=(
            f"Handshake status {status} Not Found -+-+- {{'audit-id': 'f1c2', 'content-type': "
            f"'application/json'}} -+-+- b'{{\"kind\":\"Status\",\"apiVersion\":\"v1\",\"status\":"
            f"\"Failure\",\"message\":\"{message}\",\"code\":{status}}}'"))
        return describe_exec_error(exc)

    gone = handshake(404, 'pods \\"web-1\\" not found')
    assert gone.startswith("the pod no longer exists") and "audit-id" not in gone
    assert "container does not exist" in handshake(400, "container nope is not valid for pod web-1")
    assert "not running" in handshake(400, "container main is not running")
    # Defined but not started (ImagePullBackOff): not "does not exist".
    assert "not running" in describe_exec_error(ApiException(status=500, reason='container not found ("main")'))
    assert "waiting for a node" in handshake(400, "pod unschedulable does not have a host assigned")
    assert "pods/exec" in describe_exec_error(ApiException(status=403, reason="Forbidden"))
    assert describe_exec_error(RuntimeError("boom\nmore")) == "boom"


def test_log_errors_read_as_sentences():
    import json

    from kubernetes.client import ApiException

    from tifera.logs import describe_log_error

    def api(status, message):
        exc = ApiException(status=status, reason="Bad Request")
        exc.body = json.dumps({"kind": "Status", "status": "Failure", "message": message,
                               "code": status})
        return describe_log_error(exc)

    # Messages as k3s 1.37 returns them for the demo fixtures.
    prev = api(400, 'previous terminated container "nginx" in pod "web-1" not found')
    assert prev.startswith("this container has not restarted") and "Previous" in prev
    pull = api(400, 'container "main" in pod "badimage" is waiting to start: trying and failing to pull image')
    assert "has not started yet" in pull and "image cannot be pulled" in pull
    assert "ConfigMap or Secret" in api(
        400, 'container "main" in pod "missing-config" is waiting to start: CreateContainerConfigError')
    assert "still being created" in api(
        400, 'container "main" in pod "missing-volume" is waiting to start: ContainerCreating')
    assert "container does not exist" in api(400, "container nope is not valid for pod badimage")
    assert api(404, 'pods "nosuchpod" not found').startswith("the pod no longer exists")
    assert "pods/log" in api(403, "pods is forbidden")
    assert api(400, "something new").startswith("Kubernetes: something new")
    # Never the multi-line dump with response headers.
    raw = ApiException(status=500, reason="Internal Server Error")
    assert "HTTP response headers" not in describe_log_error(raw)
    assert describe_log_error(RuntimeError("boom\nmore")) == "cannot read the log: boom"
