"""Runbook store: seeding, validation, placeholders, CRUD."""

import pytest

from tifera import config as cfg
from tifera import runbooks


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", str(tmp_path))
    s = runbooks.RunbookStore()
    s.open()
    yield s
    s.close()


def test_starters_are_seeded_once(store, tmp_path):
    first = store.list()
    assert len(first) == len(runbooks.STARTERS)
    store.delete(first[0]["id"])
    store.close()
    store.open()                     # reopening must not re-seed deleted starters
    assert len(store.list()) == len(runbooks.STARTERS) - 1


def test_tag_filter_matches_diagnosis_codes(store):
    assert [rb["title"] for rb in store.list("OOMKilled")] == ["Out of memory"]
    assert store.list("oomkilled")                     # case-insensitive
    assert store.list("nothing-like-this") == []


def test_params_and_fill():
    steps = [{"command": "nslookup {{service}}.{{namespace}}", "note": "uses {{ port }}"},
             {"command": "echo {{service}} {{pod}}"}]
    assert runbooks.params_of(steps) == ["service", "port"]
    assert runbooks.fill("nc {{service}} {{port}} {{missing}}", {"service": "db", "port": 5432}) \
        == "nc db 5432 {{missing}}"


def test_save_update_delete(store):
    rb = store.save({"title": "Restart cache", "tags": ["redis"],
                     "steps": [{"title": "flush", "command": "redis-cli FLUSHALL"}]}, "olu")
    assert rb["author"] == "olu" and rb["params"] == []
    rb2 = store.save({**rb, "title": "Flush cache"}, "ada", rb["id"])
    assert rb2["title"] == "Flush cache" and rb2["author"] == "ada"
    with pytest.raises(KeyError):
        store.save({**rb, "title": "x"}, "ada", 9999)
    assert store.delete(rb["id"]) and not store.delete(rb["id"])


@pytest.mark.parametrize("bad", [
    {"title": "", "steps": [{"command": "x"}]},
    {"title": "t", "steps": []},
    {"title": "t", "steps": [{"command": "   "}]},
    {"title": "t", "steps": [{"command": "x" * (runbooks.MAX_COMMAND + 1)}]},
    {"title": "t", "tags": ["has space"], "steps": [{"command": "x"}]},
    {"title": "t", "tags": "notalist", "steps": [{"command": "x"}]},
    {"title": "t", "steps": ["not-an-object"]},
])
def test_validation(bad):
    with pytest.raises(ValueError):
        runbooks.validate(bad)
