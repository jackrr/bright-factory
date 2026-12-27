import asyncio
import json
import sqlite3
import tomllib
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import TOKEN
from fastapi.testclient import TestClient
from test_registry import FakeHarness

from bright_registry.github import GitHub
from bright_registry.linear import Linear
from bright_registry.loops import Loop, Loops, SourceEvent, Trigger
from bright_registry.main import create_app, main
from bright_registry.registry import ME, Registry, RegistryError
from bright_registry.store import Store, now

pytestmark = pytest.mark.anyio


class FakeSource:
    fields = ("repo", "number", "body", "draft")

    def __init__(self):
        self.envs = []

    async def run(self, emit):
        pass

    async def session_env(self, event):
        self.envs.append(event)
        return {"TOKEN": f"for {event.fields['repo']}"}


def event(type="opened", id="1", at=None, **fields) -> SourceEvent:
    return SourceEvent(
        "fake",
        at or now(),
        {"type": type, "id": id, "repo": "o/r", "number": "7", **fields},
    )


REVIEW = Loop(
    name="review",
    source="fake",
    triggers=[
        Trigger(event="opened", match={"draft": "^false$"}, dedup="{repo}#{number}"),
        Trigger(event="comment", match={"body": r"^/review\b"}),
    ],
    prompt="Review it.",
)


@pytest.fixture
def harness():
    return FakeHarness()


@pytest.fixture
def loops(harness):
    registry = Registry(Store(), {"fake": harness, "other": harness})
    loops = Loops(registry, {"fake": FakeSource()})
    loops.save(REVIEW)
    return loops


async def test_a_matching_event_starts_a_loop_session(loops, harness):
    (s,) = loops.handle(event(draft="false"))
    await loops.registry.idle()

    assert (s.origin.root, s.harness, s.parent_id) == ("loop", "fake", None)
    (prompt,) = harness.prompts(s.id)[0]
    assert prompt.startswith("Review it.\n\nEvent from fake:\n")
    assert "repo: o/r" in prompt and "number: 7" in prompt


async def test_a_loop_session_archives_when_it_closes_done(loops):
    (s,) = loops.handle(event(draft="false"))
    await loops.registry.idle()

    loops.registry.close(ME, s.id)
    assert loops.store.archived(s.id) is True

    (failed,) = loops.handle(event(id="2", number="8", draft="false"))
    await loops.registry.idle()
    loops.registry.close(ME, failed.id, "failed")
    assert loops.store.archived(failed.id) is False


async def test_events_no_trigger_matches_start_nothing(loops):
    assert loops.handle(event(draft="true")) == []
    assert loops.handle(event(type="comment", body="looks good")) == []
    assert loops.handle(event(type="closed")) == []


async def test_dedup_key_runs_a_loop_once_per_key(loops):
    assert len(loops.handle(event(id="a", draft="false"))) == 1
    assert loops.handle(event(id="b", draft="false")) == []
    assert len(loops.handle(event(type="comment", id="c1", body="/review"))) == 1
    assert loops.handle(event(type="comment", id="c1", body="/review")) == []
    assert len(loops.handle(event(type="comment", id="c2", body="/review please"))) == 1


async def test_an_archived_session_still_counts_as_run(loops):
    (first,) = loops.handle(event(draft="false"))
    loops.registry.archive(first.id)
    assert loops.handle(event(id="b", draft="false")) == []


async def test_rerun_when_archived_runs_an_archived_key_again(loops):
    loops.save(REVIEW.model_copy(update={"rerun_when_archived": True}))
    (first,) = loops.handle(event(draft="false"))
    assert loops.handle(event(id="b", draft="false")) == []

    loops.registry.archive(first.id)
    (second,) = loops.handle(event(id="b", draft="false"))
    assert second.id != first.id
    assert loops.store.loop_of(second.id) == ("review", "o/r#7")
    assert loops.handle(event(id="c", draft="false")) == []


async def test_concurrency_key_runs_one_open_session_at_a_time(loops):
    loops.save(
        REVIEW.model_copy(
            update={
                "triggers": [
                    t.model_copy(update={"concurrency": "{repo}#{number}"})
                    for t in REVIEW.triggers
                ]
            }
        )
    )
    assert len(loops.handle(event(id="a", draft="false"))) == 1
    assert loops.handle(event(type="comment", id="c1", body="/review")) == []
    assert len(loops.handle(event(type="comment", id="c2", body="/review", number="8"))) == 1

    await loops.registry.idle()
    assert loops.store.has_loop_run("review", "c1")
    assert len(loops.handle(event(type="comment", id="c3", body="/review"))) == 1


async def test_an_update_during_a_review_is_reviewed_after_it(loops, harness):
    """JAC-241: a /review comment landing while the PR's review runs used to be
    dropped; it now waits and gets its own review once the review's turn ends."""
    loops.save(
        REVIEW.model_copy(
            update={
                "triggers": [
                    t.model_copy(update={"concurrency": "{repo}#{number}"})
                    for t in REVIEW.triggers
                ]
            }
        )
    )
    (first,) = loops.handle(event(id="a", draft="false"))
    assert loops.handle(event(type="comment", id="c1", body="/review")) == []

    await loops.registry.idle()

    runs = dict(loops.store.loop_runs("review", 10))
    assert runs["c1"] != first.id
    (prompt,) = harness.prompts(runs["c1"])[0]
    assert "/review" in prompt


async def test_events_deferred_before_close_wait_for_the_next_start(loops, harness):
    loops.save(
        REVIEW.model_copy(
            update={
                "triggers": [
                    t.model_copy(update={"concurrency": "{repo}#{number}"})
                    for t in REVIEW.triggers
                ]
            }
        )
    )
    gate = asyncio.Event()
    (first,) = loops.handle(event(id="a", draft="false"))
    harness.behavior[first.id] = lambda turn: gate.wait()
    assert loops.handle(event(type="comment", id="c1", body="/review")) == []

    await loops.aclose()
    gate.set()
    await loops.registry.idle()
    assert loops.store.has_loop_run("review", "c1") is False
    assert [name for _, name, _ in loops.store.pending()] == ["review"]

    restarted = Loops(loops.registry, {"fake": FakeSource()})
    restarted.start()
    await loops.registry.idle()
    assert loops.store.has_loop_run("review", "c1")


def test_store_adds_the_concurrency_column_to_old_loop_runs(tmp_path):
    db = sqlite3.connect(tmp_path / "r.db")
    db.execute("CREATE TABLE loop_runs (loop TEXT, key TEXT, session_id TEXT, event TEXT)")
    db.close()
    store = Store(tmp_path / "r.db")
    assert store.loop_run_sessions("review", "o/r#7") == []


async def test_max_concurrent_caps_the_loops_running_sessions(loops):
    loops.save(REVIEW.model_copy(update={"max_concurrent": 1}))
    assert len(loops.handle(event(id="a", draft="false", number="1"))) == 1
    assert loops.handle(event(id="b", draft="false", number="2")) == []
    await loops.registry.idle()
    assert loops.store.has_loop_run("review", "o/r#2")


async def test_max_concurrent_two_runs_two_sessions_at_once(loops):
    loops.save(REVIEW.model_copy(update={"max_concurrent": 2}))
    assert len(loops.handle(event(id="a", draft="false", number="1"))) == 1
    assert len(loops.handle(event(id="b", draft="false", number="2"))) == 1
    assert loops.handle(event(id="c", draft="false", number="3")) == []
    await loops.registry.idle()
    assert loops.store.has_loop_run("review", "o/r#3")


def test_max_concurrent_must_be_positive():
    with pytest.raises(ValueError):
        Loop(**{**REVIEW.model_dump(), "max_concurrent": 0})


async def test_events_from_before_the_loop_are_ignored(loops):
    assert loops.handle(event(at=now() - timedelta(days=1), draft="false")) == []


async def test_disabled_loops_and_other_sources_are_skipped(loops):
    loops.save(REVIEW.model_copy(update={"enabled": False}))
    assert loops.handle(event(draft="false")) == []
    loops.save(REVIEW)
    other = SourceEvent("elsewhere", now(), {"type": "opened", "id": "1", "draft": "false"})
    assert loops.handle(other) == []


async def test_saving_over_a_loop_keeps_when_it_was_created(loops):
    created = loops.store.get_loop("review")[1]
    loops.save(REVIEW.model_copy(update={"prompt": "Review it harder."}))
    assert loops.store.get_loop("review")[1] == created
    assert loops.get("review").prompt == "Review it harder."


async def test_loop_sessions_get_their_sources_env(loops):
    (s,) = loops.handle(event(draft="false"))
    assert await loops.registry.session_env(s) == {"TOKEN": "for o/r"}
    other = loops.registry.create_session(None, harness="fake")
    assert await loops.registry.session_env(other) == {}


async def test_harness_and_model_come_from_the_loop(loops):
    loops.save(REVIEW.model_copy(update={"harness": "other", "model": "opus"}))
    (s,) = loops.handle(event(draft="false"))
    assert (s.harness, s.model) == ("other", "opus")


@pytest.mark.parametrize(
    "change, error",
    [
        ({"source": "nope"}, "unknown source"),
        ({"harness": "nope"}, "unknown harness"),
        ({"triggers": []}, "at least one trigger"),
        ({"triggers": [Trigger(event="opened", match={"color": "x"})]}, "unknown event field"),
        ({"triggers": [Trigger(event="opened", match={"body": "("})]}, "bad regex"),
        ({"triggers": [Trigger(event="opened", dedup="{secret}")]}, "dedup"),
        ({"triggers": [Trigger(event="opened", dedup="{repo.__class__}")]}, "dedup"),
        ({"triggers": [Trigger(event="opened", concurrency="{secret}")]}, "concurrency"),
    ],
)
async def test_save_checks_the_loop(loops, change, error):
    with pytest.raises(RegistryError, match=error):
        loops.save(REVIEW.model_copy(update=change))


def test_config_seeds_loops_agents_cannot_change(tmp_path, monkeypatch, capsys):
    definition = (Path(__file__).parents[2] / "agents" / "code-review.toml").read_text()
    cfg = tmp_path / "registry.toml"
    cfg.write_text(
        f'db = "{tmp_path / "r.db"}"\n[harness.claude-code]\ncommand = "x"\nsandbox = {{ image = "i" }}\n'
        f"[github]\napp_id = 1\n[loop.code-review]\n"
        + definition.replace("[[triggers]]", "[[loop.code-review.triggers]]")
    )
    monkeypatch.setenv("BRIGHT_REGISTRY_CONFIG", str(cfg))
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    from bright_registry import config

    (seeded,) = config.load().loops
    registry = Registry(Store(tmp_path / "r.db"), {"claude-code": FakeHarness()})
    loops = Loops(registry, {"github": GitHub})
    loops.save(REVIEW.model_copy(update={"name": "mine", "source": "github", "triggers": [Trigger(event="x")]}))
    loops.save(REVIEW.model_copy(update={"name": "old", "source": "github", "triggers": [Trigger(event="x")]}))
    loops.seed([seeded.model_copy(update={"name": "old"})])
    loops.seed([seeded])

    assert {(lp.name, lp.seeded) for lp in loops.loops()} == {("code-review", True), ("mine", False)}
    with pytest.raises(RegistryError, match="registry config"):
        loops.save(seeded)
    with pytest.raises(RegistryError, match="registry config"):
        loops.delete("code-review")

    main(["loops"])
    printed = json.loads(capsys.readouterr().out)
    assert {(lp["name"], lp["seeded"]) for lp in printed} == {("code-review", True), ("mine", False)}


async def test_code_review_triggers():
    definition = Path(__file__).parents[2] / "agents" / "code-review.toml"
    loop = Loop(**tomllib.loads(definition.read_text()), name="code-review")
    registry = Registry(Store(), {"claude-code": FakeHarness()})
    loops = Loops(registry, {"github": GitHub})
    loops.save(loop)

    def gh(type, id, **fields):
        base = {"repo": "o/r", "number": "7", "association": "OWNER", "draft": "false"}
        return SourceEvent("github", now(), {"type": type, "id": id, **base, **fields})

    assert loops.handle(gh("pull_request.opened", "o", association="NONE")) == []
    assert loops.handle(gh("pull_request.opened", "o", draft="true")) == []
    assert len(loops.handle(gh("pull_request.ready_for_review", "r"))) == 1
    assert loops.handle(gh("pull_request.opened", "o")) == []
    assert loops.handle(gh("issue_comment.created", "c1", body="/reviewer")) == []
    assert loops.handle(gh("issue_comment.created", "c2", body="/review", association="NONE")) == []
    assert loops.handle(gh("issue_comment.created", "c3", body="/review")) == []
    await registry.idle()
    assert len(loops.handle(gh("issue_comment.created", "c4", body=" /review the auth"))) == 1


async def test_dev_linear_loop_starts_a_dev_session_per_issue():
    definition = Path(__file__).parents[2] / "agents" / "dev-linear.toml"
    loop = Loop(**tomllib.loads(definition.read_text()), name="dev-linear")
    registry = Registry(Store(), {"dev": FakeHarness()})
    loops = Loops(registry, {"linear": Linear("id", "secret")})
    loops.save(loop)

    assert loop.harness == "dev" and loop.max_concurrent == 2
    assert loop.rerun_when_archived
    fields = {
        "type": "issue.eligible",
        "id": "JAC-7",
        "identifier": "JAC-7",
        "title": "Fix it",
        "url": "https://linear.app/x/issue/JAC-7",
        "description": "Do it.",
    }
    eligible = SourceEvent("linear", now(), fields)
    (s,) = loops.handle(eligible)
    assert s.harness == "dev"
    assert loops.handle(eligible) == []
    await registry.idle()

    registry.archive(s.id)
    (again,) = loops.handle(eligible)
    assert again.id != s.id
    assert loops.handle(eligible) == []
    await registry.idle()
    await loops.sources["linear"].aclose()


def test_chat_api_lists_loops_with_their_latest_runs(harness):
    store = Store()
    store.add_device("laptop", TOKEN)
    registry = Registry(store, {"fake": harness})
    app = create_app(registry, sources={"fake": FakeSource()})
    with TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        loops = app.state.loops
        loops.save(REVIEW)
        first = c.portal.call(loops.handle, event(draft="false", number="1"))[0]
        second = c.portal.call(loops.handle, event(type="comment", id="c2", body="/review"))[0]
        c.portal.call(registry.idle)

        (listed,) = c.get("/api/v1/loops").json()["loops"]

    assert listed["name"] == "review" and listed["seeded"] is False
    assert listed["harness"] is None and listed["triggers"][0]["dedup"] == "{repo}#{number}"
    assert [(r["key"], r["session"]["id"]) for r in listed["runs"]] == [
        ("c2", second.id),
        ("o/r#1", first.id),
    ]
