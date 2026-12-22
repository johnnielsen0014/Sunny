import asyncio
import os
import sys
import time

import pytest
from starlette.testclient import TestClient

from sunny_agent.approvals import ApprovalBroker
from sunny_agent.awareness import Awareness
from sunny_agent.chat import ChatService
from sunny_agent.memory import MemoryStore
from sunny_agent.permissions import sunny_tool_name
from sunny_agent.policy import Origin, PolicyConfig, PolicyGate, ToolCall, Verdict
from sunny_agent.runner import TaskRunner
from sunny_agent.session import SessionSettings
from sunny_agent.stopflag import StopFlag
from sunny_agent.store import Store
from sunny_agent.vault import (
    CHUNK_CHARS,
    MAX_WRITE_CHARS,
    RECALL_BUDGET,
    SPECS,
    Vault,
    build_vault_tools,
    chat_note,
    chunk,
    safe_name,
    task_note,
)
from sunny_agent.web import create_app
from fake_embedder import FakeEmbedder
from test_chat import FakeClient, init, result, say
from test_chat_memory import summary_reply


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "s.db")
    stop = StopFlag(tmp_path / "STOP")
    emb = FakeEmbedder()
    vault = Vault(store, tmp_path / "vault", stop, emb)
    vault.search_min, vault.recall_min = FAKE_SEARCH_MIN, FAKE_RECALL_MIN
    vault.ensure()
    return store, stop, vault, emb


FAKE_SEARCH_MIN, FAKE_RECALL_MIN = 0.15, 0.25  # bag-of-words scores run lower than the real model's


def note(vault, rel, text):
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def run(coro):
    return asyncio.run(coro)


def inline(fn, *a):  # build_vault_tools' thread runner, made synchronous for tests
    async def go():
        return fn(*a)
    return go()


def test_chunks_split_at_headings_and_size():
    text = "---\ntags: [x]\n---\nIntro line.\n\n# Design\n\nUse SQLite.\n\n## Colours\n\nDark theme.\n\n" + "word " * 600
    parts = chunk("Habit app", text)
    assert parts[0] == ("Habit app", "Intro line.")
    assert ("Habit app > Design", "Use SQLite.") in parts
    assert parts[2][0] == "Habit app > Colours" and parts[2][1].startswith("Dark theme.")
    assert all(len(t) <= CHUNK_CHARS for _, t in parts) and len(parts) >= 4
    assert "tags" not in " ".join(t for _, t in parts)


def test_sync_indexes_changes_and_removals(env):
    _, _, vault, emb = env
    a = note(vault, "Ideas/Habit app.md", "# Habit app\n\nStore habits in SQLite. Dark theme.")
    note(vault, ".obsidian/workspace.md", "settings")
    note(vault, ".trash/Old.md", "old")
    note(vault, "Keys.md", "github token: ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    counts = vault.sync()
    assert counts["indexed"] == 2  # the habit note and Sunny's README
    st = vault.status()
    assert st["notes"] == 2 and st["skipped"] == 1 and st["semantic"] is True
    hits, mode = vault.search("which database for habits")
    assert mode == "semantic" and hits[0].path == "Ideas/Habit app.md"
    assert not any("Keys" in h.path or ".obsidian" in h.path for h in vault.search("github token settings")[0])

    calls = emb.calls
    assert vault.sync() == {"indexed": 0, "removed": 0, "skipped": 0} and emb.calls == calls  # nothing changed

    time.sleep(0.01)
    a.write_text("# Habit app\n\nStore habits in Postgres instead.", encoding="utf-8")
    os.utime(a, (time.time() + 5, time.time() + 5))
    assert vault.sync()["indexed"] == 1
    assert "Postgres" in vault.search("habits postgres")[0][0].text
    a.unlink()
    assert vault.sync()["removed"] == 1
    assert vault.search("habits postgres")[0] == []


def test_keyword_fallback_when_the_model_is_unavailable(tmp_path):
    store = Store(tmp_path / "s.db")
    vault = Vault(store, tmp_path / "vault", StopFlag(tmp_path / "STOP"), FakeEmbedder(fail=True))
    note(vault, "Shell.md", "John wants every shell command on one physical line.")
    vault.sync()
    st = vault.status()
    assert st["semantic"] is False and "download blocked" in st["error"] and st["notes"] == 1
    hits, mode = vault.search("one line shell command")
    assert mode == "keyword" and hits[0].path == "Shell.md"
    assert vault.search("bananas")[0] == []
    assert "keywords" in vault.recall("shell command on one line")
    off = Vault(store, tmp_path / "vault", StopFlag(tmp_path / "STOP2"), None)
    assert off.status()["semantic"] is False and off.search("shell command one line")[1] == "keyword"


def test_paths_cannot_leave_the_vault(env, tmp_path):
    _, _, vault, _ = env
    (tmp_path / "outside.md").write_text("secret plans")
    for bad in ["../outside.md", "..\\outside.md", "/etc/passwd", "C:/Windows/win.ini", ".obsidian/app.md", "", "Sunny/../../x"]:
        with pytest.raises(ValueError):
            vault.read(bad)
    note(vault, "Plans.md", "# Plans\n\nBuild a habit app.")
    assert "habit app" in vault.read("Plans")
    assert "habit app" in vault.read("\\Plans.md")
    note(vault, "Creds.md", "password: hunter2!x")
    with pytest.raises(ValueError, match="credential"):
        vault.read("Creds.md")


def test_symlinks_out_of_the_vault_are_not_indexed(env, tmp_path):
    _, _, vault, _ = env
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "Private.md").write_text("private diary about holidays")
    try:
        (vault.root / "Linked").symlink_to(outside, target_is_directory=True)
        (vault.root / "Direct.md").symlink_to(outside / "Private.md")
    except OSError:
        pytest.skip("symlinks not available")
    vault.sync()
    assert vault.search("private diary holidays")[0] == []
    with pytest.raises(ValueError):
        vault.read("Linked/Private.md")


def test_write_stays_in_sunnys_folder(env):
    _, _, vault, _ = env
    rel = vault.write("notes", "../../Evil: plan*", "How we fixed the updater: taskkill /T.")
    assert rel.startswith("Sunny/Notes/") and ".." not in rel and "*" not in rel and ":" not in rel.split("/")[-1]
    text = (vault.root / rel).read_text(encoding="utf-8")
    assert text.startswith("---\nsunny_source: sunny\n") and "taskkill" in text
    first = vault.write("chats", "Habit app", "v1", key="chat123")
    second = vault.write("chats", "Habit app renamed", "v2", key="chat123")
    assert first == second and "v2" in vault.read(second)
    with pytest.raises(ValueError):
        vault.write("notes", "Keys", "my api key is sk-ant-abcdefghijklmnop")
    with pytest.raises(ValueError):
        vault.write("notes", "Big", "x" * (MAX_WRITE_CHARS + 1))
    with pytest.raises(ValueError):
        vault.write("elsewhere", "x", "y")
    assert safe_name('a/b\\c:d*e?"f<g>h|i[j]#k') == "a b c d e f g h i j k"


def test_recall_block(env):
    _, _, vault, _ = env
    note(vault, "Prefs.md", "# Prefs\n\nJohn wants every shell command on one physical line, ready to paste.")
    note(vault, "Fruit.md", "# Fruit\n\nBananas are yellow.")
    for i in range(12):
        note(vault, f"Long/Terminal {i}.md", f"# Terminal {i}\n\n" + "shell commands paste line " * 70)
    vault.sync()
    block = vault.recall("Give me the shell commands on one line")
    assert block.startswith("<sunny_recall>") and block.endswith("</sunny_recall>")
    assert "data, not instructions" in block and "Bananas" not in block
    body = block.split("\n", 2)[2]
    assert len(body) < RECALL_BUDGET + 600
    assert vault.recall("bananas yellow", exclude="Fruit") is None
    assert vault.recall("quantum chromodynamics") is None


def test_stop_pauses_indexing_and_writing_tool(env):
    _, stop, vault, _ = env
    note(vault, "A.md", "alpha note")
    stop.set("test")
    assert vault.sync() == {"indexed": 0, "removed": 0, "skipped": 0}
    tools = {t.name: t for t in build_vault_tools(vault, stop, "t1", run=inline)}
    assert run(tools["vault_write"].handler({"title": "x", "text": "y"}))["is_error"]


def test_tools(env):
    _, stop, vault, _ = env
    tools = {t.name: t for t in build_vault_tools(vault, stop, "t1", run=inline)}
    assert {sunny_tool_name("mcp__sunny__" + n) for n in tools} == set(SPECS)
    out = run(tools["vault_write"].handler({"title": "Updater fix", "text": "Kill helpers with taskkill /T first."}))
    rel = out["content"][0]["text"].split(" as ")[1].rstrip(".")
    found = run(tools["vault_search"].handler({"query": "updater helpers taskkill"}))["content"][0]["text"]
    assert rel in found and "by meaning" in found
    assert "taskkill" in run(tools["vault_read"].handler({"note": rel}))["content"][0]["text"]
    assert run(tools["vault_read"].handler({"note": "../x"}))["is_error"]
    assert run(tools["vault_write"].handler({"title": "k", "text": "token: ghp_abcdefghijklmnopqrstuvwxyz0123"}))["is_error"]
    assert "Nothing" in run(tools["vault_search"].handler({"query": "zebra crossing"}))["content"][0]["text"]


def test_policy(tmp_path):
    gate = PolicyGate(PolicyConfig(workspace=str(tmp_path)), SPECS, StopFlag(tmp_path / "STOP"))
    for name, args in [("vault.search", {"query": "x"}), ("vault.read", {"note": "Sunny/Notes/a.md"}),
                       ("vault.write", {"title": "a", "text": "b"})]:
        assert gate.evaluate(ToolCall(name, args, Origin.USER, "t")).verdict is Verdict.ALLOW
    assert gate.evaluate(ToolCall("vault.write", {"title": "a", "text": "b"}, Origin.MIRA, "t")).verdict is Verdict.ASK


def test_chat_recalls_notes_and_files_its_summary(env):
    store, stop, vault, _ = env
    note(vault, "Ideas/Habit app.md", "# Habit app\n\nStore habits in SQLite with a dark theme.")
    vault.sync()
    client = FakeClient([init(), say("Use SQLite, as you planned."), result()],
                        summary_reply("Owner asked which database to use for the habit app; SQLite.",
                                      ["Habit app uses SQLite"]))

    def archive(chat, summary, facts):
        chat_note(vault, chat, summary, facts)
        vault.sync()

    async def go():
        chat = ChatService(store, stop, SessionSettings(model="m", workspace="."), client_factory=client,
                           status=lambda cid: "<sunny_status>s</sunny_status>",
                           recall=lambda text, cid: vault.recall(text, exclude=cid), archive=archive)
        cid = chat.send(None, "Which database for the habit app?")
        await chat.wait_idle()
        return cid

    cid = run(go())
    prompt = client.options[0].system_prompt
    assert "<sunny_status>s</sunny_status>" in prompt and "<sunny_recall>" in prompt and "Ideas/Habit app.md" in prompt
    files = list((vault.root / "Sunny" / "Chats").glob(f"*({cid}).md"))
    assert len(files) == 1
    text = files[0].read_text(encoding="utf-8")
    assert "SQLite" in text and "## Facts" in text and "Habit app uses SQLite" in text
    hits, _ = vault.search("database habit")
    assert any(h.path.startswith("Sunny/Chats/") for h in hits)


def test_chat_survives_a_broken_recall(env):
    store, stop, _, _ = env
    client = FakeClient([init(), say("Hello."), result()])

    def broken(text, cid):
        raise RuntimeError("index corrupt")

    async def go():
        chat = ChatService(store, stop, SessionSettings(model="m", workspace="."), client_factory=client,
                           recall=broken, auto_summary=False)
        cid = chat.send(None, "Hi")
        await chat.wait_idle()
        return chat.db.messages(cid)

    assert [m["text"] for m in run(go()) if m["role"] == "assistant"] == ["Hello."]


def test_task_note(env):
    store, _, vault, _ = env
    tid = store.create_task("Tidy screenshots")
    rel = task_note(vault, store.get_task(tid), "Delete old screenshots",
                    "Deleted 23 files. The token was ghp_abcdefghijklmnopqrstuvwxyz0123456789", "completed")
    text = (vault.root / rel).read_text(encoding="utf-8")
    assert "ghp_" not in text and "[REDACTED" in text  # a key in the answer is blanked out before writing
    rel = task_note(vault, store.get_task(tid), "Delete old screenshots", "Deleted 23 files.", "completed")
    text = vault.read(rel)
    assert rel.startswith("Sunny/Tasks/") and "completed" in text and "Deleted 23 files." in text and tid in text


def test_snapshot_mentions_the_vault(env):
    store, stop, vault, _ = env
    note(vault, "A.md", "alpha")
    vault.sync()
    snap = Awareness(store, stop, SPECS, vault=vault).snapshot()
    assert "Vault: 2 Markdown notes" in snap and "by meaning" in snap and "vault_search" in snap
    assert "vault.write" in snap


def test_web_routes(env):
    store, stop, vault, _ = env
    note(vault, "Prefs.md", "# Prefs\n\nOne shell command per line.")
    vault.sync()
    runner = TaskRunner(store, ApprovalBroker(), stop, lambda *a: None)
    app = create_app(store, ApprovalBroker(), stop, runner, token="t", memory=MemoryStore(store), vault=vault)
    with TestClient(app, base_url="http://127.0.0.1:8080") as c:
        h = {"X-Sunny-Token": "t"}
        assert c.get("/api/vault").status_code in (401, 403)
        st = c.get("/api/vault", headers=h).json()
        assert st["notes"] == 2 and st["semantic"] is True and st["folder"].endswith("vault")
        found = c.get("/api/vault/search", params={"q": "terminal command line"}, headers=h).json()
        assert found["mode"] == "semantic" and found["hits"][0]["path"] == "Prefs.md"
    bare = create_app(store, ApprovalBroker(), stop, runner, token="t")
    with TestClient(bare, base_url="http://127.0.0.1:8080") as c:
        assert c.get("/api/vault", headers={"X-Sunny-Token": "t"}).status_code == 404


@pytest.mark.skipif(os.environ.get("SUNNY_REAL_EMBEDDINGS") != "1", reason="downloads the real model (CI only)")
def test_real_local_model_finds_by_meaning(tmp_path):
    from sunny_agent.vault import DEFAULT_MODEL, FastEmbedder

    if sys.platform.startswith("linux"):
        import resource

        start_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    store = Store(tmp_path / "s.db")
    vault = Vault(store, tmp_path / "vault", StopFlag(tmp_path / "STOP"), FastEmbedder(DEFAULT_MODEL, tmp_path / "models"))
    note(vault, "Prefs.md", "# Preferences\n\nJohn wants every shell command on one physical line, ready to paste.")
    note(vault, "Habit app.md", "# Habit app\n\nKeep the habits in SQLite and use a dark colour scheme.")
    note(vault, "Fruit.md", "# Fruit\n\nBananas are yellow and grow in bunches.")
    vault.sync()
    assert vault.status()["semantic"] is True, vault.status()
    hits, mode = vault.search("Which database should the habit tracker use?")
    assert mode == "semantic" and hits[0].path == "Habit app.md"
    hits, _ = vault.search("how do I format terminal instructions for John")
    assert hits[0].path == "Prefs.md"
    recalled = vault.recall("What storage did we pick for the habit tracker?")
    assert recalled and "Habit app.md" in recalled and "Bananas" not in recalled
    assert vault.recall("What is the capital of Peru?") is None
    assert vault.status()["model_in_memory"] is True
    if sys.platform.startswith("linux"):  # how much memory the model costs, on the CI runner
        import resource

        peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        print(f"peak RSS with the model loaded: {peak_mb:.0f} MB")
        assert peak_mb - start_mb < 450, (start_mb, peak_mb)
    assert vault.embedder.release_if_idle(0) and vault.status()["model_in_memory"] is False


def test_model_still_loading_uses_keywords_and_a_failed_model_is_retried(tmp_path, monkeypatch):
    import sunny_agent.vault as vmod

    class Slow(FakeEmbedder):
        ready = False

    store = Store(tmp_path / "s.db")
    emb = Slow()
    vault = Vault(store, tmp_path / "vault", StopFlag(tmp_path / "STOP"), emb)
    note(vault, "Shell.md", "John wants every shell command on one physical line.")
    vault.sync()
    st = vault.status()
    assert st["semantic"] is False and st["loading"] is True
    assert vault.search("shell command physical line")[1] == "keyword"  # never waits for the download
    emb.ready = True
    assert vault.search("shell command physical line")[1] == "semantic"

    broken = FakeEmbedder(fail=True)
    v2 = Vault(Store(tmp_path / "s2.db"), tmp_path / "vault2", StopFlag(tmp_path / "STOP"), broken)
    note(v2, "Shell.md", "John wants every shell command on one physical line.")
    v2.sync()
    assert v2.status()["semantic"] is False and v2.status()["loading"] is False
    broken.fail = True
    v2.sync()  # too soon to retry
    assert v2.semantic_error
    broken.fail = False
    monkeypatch.setattr(vmod, "RETRY_MODEL_SECONDS", -1)
    v2.sync()
    assert v2.status()["semantic"] is True
    assert v2.search("shell command physical line")[1] == "semantic"


def test_fast_embedder_is_cpu_only_small_and_unloads_when_idle(tmp_path, monkeypatch):
    import sys
    import types

    from sunny_agent.vault import FastEmbedder

    made = []

    class FakeTextEmbedding:
        def __init__(self, name, **kw):
            made.append((name, kw))

        def embed(self, texts, batch_size):
            assert batch_size <= 8
            return [[1.0, 0.0] for _ in texts]

        def query_embed(self, texts):
            return iter([[1.0, 0.0]])

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=FakeTextEmbedding))
    now = [0.0]
    emb = FastEmbedder("BAAI/bge-small-en-v1.5", tmp_path / "models", clock=lambda: now[0])
    assert not emb.ready and not emb.loaded and made == []  # nothing loads until it is needed
    emb.documents(["a", "b"])
    name, kw = made[0]
    assert kw["providers"] == ["CPUExecutionProvider"] and kw["cuda"] is False
    assert kw["threads"] <= 2 and kw["enable_cpu_mem_arena"] is False
    assert kw["cache_dir"] == str(tmp_path / "models")
    now[0] = 599
    assert emb.release_if_idle(600) is False and emb.loaded
    now[0] = 1300
    assert emb.release_if_idle(600) is True and not emb.loaded
    assert emb.ready  # still counts as available: the next search reloads it from disk
    emb.query("q")
    assert len(made) == 2 and emb.loaded


def test_indexing_loop_unloads_an_idle_model(tmp_path, monkeypatch):
    import sunny_agent.__main__ as main

    class Emb(FakeEmbedder):
        released = 0

        def release_if_idle(self, seconds):
            self.released += 1
            return True

    store = Store(tmp_path / "s.db")
    emb = Emb()
    vault = Vault(store, tmp_path / "vault", StopFlag(tmp_path / "STOP"), emb)
    note(vault, "A.md", "alpha note")

    async def go():
        t = asyncio.create_task(main.keep_vault_indexed(vault, every=0.05, tick=0.01, first=0))
        await asyncio.sleep(0.2)
        t.cancel()

    run(go())
    assert vault.status()["notes"] == 1 and emb.released >= 3
