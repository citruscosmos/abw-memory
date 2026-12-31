import json

import pytest

from abw_memory.ops import Memory
from abw_memory.store import MemoryError_, Store


@pytest.fixture
def mem(tmp_path):
    Store(tmp_path / "memory").init()
    return Memory(str(tmp_path / "memory")).open()


def test_related_after_writing_and_undo(mem):
    a = mem.add(summary="PR #3 をマージした", type="event", key="log:1", check_similar=False)["id"]
    b = mem.add(summary="Pull request 3: faster search", type="event", key="gh:3", check_similar=False)["id"]
    res = mem.annotate_related(a, b, reason="names PR #3")
    assert res["related"] == [b]
    shown = mem.show(b)["record"]
    assert shown["referred_by"] == [a]
    assert mem.show(a)["record"]["related"] == [b]
    mem.annotate_related(a, b, undo=True)
    assert mem.show(a)["record"]["related"] == []
    with pytest.raises(MemoryError_):
        mem.annotate_related(a, a)


def test_related_survives_reindex(mem):
    a = mem.add(summary="one", type="event", key="k:1", check_similar=False)["id"]
    b = mem.add(summary="two", type="event", key="k:2", check_similar=False)["id"]
    mem.annotate_related(a, b)
    mem2 = Memory(str(mem.store.root)).open()
    mem2.index.rebuild()
    assert mem2.show(a)["record"]["related"] == [b]


def test_identify_and_resolve(mem):
    mem.entity_add("person", "Octo", id="person/octo")
    mem.entity_add("person", "Other", id="person/other")
    assert mem.entity_identify("person/octo", ["github:octocat"])["added"] == ["github:octocat"]
    assert mem.entity_identify("person/octo", ["github:OctoCat"])["added"] == []
    assert mem.resolve("someone", identifier="github:octocat")["resolved"] == "person/octo"
    with pytest.raises(MemoryError_) as e:
        mem.entity_identify("person/other", ["github:octocat"])
    assert e.value.code == "identifier_taken"
    with pytest.raises(MemoryError_):
        mem.entity_identify("person/octo", ["nocolon"])
    assert any(json.loads(l)["op"] == "identify" for l in (mem.store.root / "journal/identity.jsonl").read_text().splitlines())
