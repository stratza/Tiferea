"""fsops command construction and exec-status handling (no cluster: the exec
transport is replaced by fakes)."""

import json

import pytest

from tifera import fsops


class FakeExec:
    """Stands in for the kubernetes WSClient of a finished exec."""

    def __init__(self, stdout=b"", stderr=b"", status=None):
        self._stdout = stdout
        self._stderr = stderr
        self._status = status
        self.closed = False

    def is_open(self):
        return False

    def update(self, timeout=0):
        pass

    def peek_stdout(self):
        return bool(self._stdout)

    def read_stdout(self):
        out, self._stdout = self._stdout, b""
        return out

    def peek_stderr(self):
        return bool(self._stderr)

    def read_stderr(self):
        err, self._stderr = self._stderr, b""
        return err

    def read_channel(self, channel):
        return self._status or b""

    def close(self):
        self.closed = True


SUCCESS = json.dumps({"status": "Success"}).encode()


def _failure(code: int, message: str = "boom") -> bytes:
    return json.dumps({"status": "Failure", "message": message,
                       "details": {"causes": [{"reason": "ExitCode",
                                               "message": str(code)}]}}).encode()


@pytest.fixture
def argv_log(monkeypatch):
    calls = []

    def fake_run(namespace, pod, container, argv, *, stdin_bytes=None, timeout=60):
        calls.append(argv)
        return 0, b"", b""

    monkeypatch.setattr(fsops, "run", fake_run)
    return calls


def test_paths_are_never_parsed_as_options(argv_log):
    fsops.list_dir("ns", "p", "c", "-rf")
    fsops.read_file("ns", "p", "c", "-x", 10)
    fsops.mkdir("ns", "p", "c", "-p")
    fsops.rename("ns", "p", "c", "-a", "-b")
    fsops.delete("ns", "p", "c", "-rf")
    fsops.chmod("ns", "p", "c", "-v", "644")
    fsops.stat_mtime("ns", "p", "c", "-l")
    fsops.stat_size("ns", "p", "c", "-l")
    for argv in argv_log:
        assert "--" in argv, argv
        # every user path comes after the separator
        tail = argv[argv.index("--") + 1:]
        assert tail and all(a.startswith("-") for a in tail), argv


def test_chmod_mode_validation():
    for good in ("644", "0755", "u+x", "go-w", "a=rX,u+w", "+x", "u=rwx,g=rx,o="):
        assert fsops.valid_mode(good), good
    for bad in ("", "-R", "--", "999", "u+x;rm", "u+x -R", "7777777", "u+q"):
        assert not fsops.valid_mode(bad), bad
    with pytest.raises(fsops.ExecError):
        fsops.chmod("ns", "p", "c", "/x", "-R")


def test_missing_exit_status_is_a_failure():
    assert fsops._exit_info(FakeExec(status=SUCCESS)) == (0, "")
    code, msg = fsops._exit_info(FakeExec(status=b""))
    assert code != 0 and "without an exit status" in msg
    code, _ = fsops._exit_info(FakeExec(status=b"not json"))
    assert code != 0
    assert fsops._exit_info(FakeExec(status=_failure(2, "nope"))) == (2, "nope")


def test_download_fails_fast_instead_of_empty_200(monkeypatch):
    monkeypatch.setattr(fsops, "exists", lambda *a: True)
    fake = FakeExec(stderr=b"cat: /secret: Permission denied", status=_failure(1))
    monkeypatch.setattr(fsops, "_connect", lambda *a, **k: fake)
    with pytest.raises(fsops.ExecError, match="Permission denied"):
        fsops.download("ns", "p", "c", "/secret", as_tar=False)
    assert fake.closed


def test_download_streams_and_empty_file_is_fine(monkeypatch):
    monkeypatch.setattr(fsops, "exists", lambda *a: True)
    monkeypatch.setattr(fsops, "_connect",
                        lambda *a, **k: FakeExec(stdout=b"hello", status=SUCCESS))
    assert b"".join(fsops.download("ns", "p", "c", "/f", as_tar=False)) == b"hello"

    monkeypatch.setattr(fsops, "_connect", lambda *a, **k: FakeExec(status=SUCCESS))
    assert b"".join(fsops.download("ns", "p", "c", "/empty", as_tar=False)) == b""


def test_download_tar_separates_name(monkeypatch):
    seen = {}
    monkeypatch.setattr(fsops, "exists", lambda *a: True)

    def fake_connect(namespace, pod, container, argv, **kw):
        seen["argv"] = argv
        return FakeExec(stdout=b"\x1f\x8b", status=SUCCESS)

    monkeypatch.setattr(fsops, "_connect", fake_connect)
    list(fsops.download("ns", "p", "c", "/data/-weird/", as_tar=True))
    assert seen["argv"] == ["tar", "-cz", "-C", "/data", "--", "-weird"]
