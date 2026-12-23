"""Worker behaviour with an in-memory stand-in for the Supabase client."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import worker
from product.store import ProductStore


class Query:
    def __init__(self, client, table):
        self.client, self.table, self.op, self.filters, self.values = client, table, "select", [], None

    def select(self, *_): self.op = "select"; return self
    def update(self, values): self.op, self.values = "update", values; return self
    def delete(self): self.op = "delete"; return self
    def eq(self, k, v): self.filters.append(("eq", k, v)); return self
    def in_(self, k, v): self.filters.append(("in", k, list(v))); return self
    def lte(self, k, v): self.filters.append(("lte", k, v)); return self

    def _match(self, row):
        for kind, k, v in self.filters:
            if kind == "eq" and row.get(k) != v: return False
            if kind == "in" and row.get(k) not in v: return False
            if kind == "lte" and not (row.get(k) and row[k] <= v): return False
        return True

    def execute(self):
        self.client.log.append((self.table, self.op, self.filters, self.values))
        if (self.table, self.op) in self.client.fail:
            raise RuntimeError(f"simulated failure: {self.table} {self.op}")
        rows = self.client.tables.setdefault(self.table, [])
        hit = [r for r in rows if self._match(r)]
        if self.op == "update":
            for r in hit: r.update(self.values)
        if self.op == "delete":
            self.client.tables[self.table] = [r for r in rows if r not in hit]
        return SimpleNamespace(data=hit)


class FakeClient:
    def __init__(self, tables=None, fail=()):
        self.tables, self.fail, self.log, self.rpcs = tables or {}, set(fail), [], []

    def table(self, name): return Query(self, name)

    def rpc(self, name, params=None):
        self.rpcs.append((name, params))
        data = self.claim if name == "claim_next_verification_run" else "FAILED"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=data))

    claim: list = []


class Store:
    def __init__(self, fail=False): self.fail, self.deleted = fail, []
    def delete(self, path):
        if self.fail: raise RuntimeError("already deleted by lifecycle rule")
        self.deleted.append(path)


def test_purge_removes_revisions_before_assets_and_survives_failures():
    client = FakeClient({
        "assets": [{"id": "a1", "object_path": "r2://b/1", "expires_at": "2000-01-01"},
                   {"id": "a2", "object_path": "r2://b/2", "expires_at": "2000-01-01"}],
        "revisions": [{"id": "r1", "asset_id": "a1"}],
    })
    removed = worker.purge_expired_media(client, Store(fail=True))
    assert removed == 2 and client.tables["assets"] == [] and client.tables["revisions"] == []
    deletes = [(t, f[0][2]) for t, op, f, _ in client.log if op == "delete"]
    assert deletes.index(("revisions", "a1")) < deletes.index(("assets", "a1"))


def test_purge_failure_on_one_asset_does_not_raise():
    client = FakeClient({"assets": [{"id": "a1", "object_path": "x", "expires_at": "2000-01-01"}]}, fail={("revisions", "delete")})
    assert worker.purge_expired_media(client, Store()) == 0  # logged, retried next sweep


def test_job_with_foreign_asset_fails_permanently_without_processing():
    client = FakeClient({"assets": [{"id": "edit", "campaign_id": "someone-else", "object_path": "x", "original_name": "e.mp4"}]})
    client.claim = [{"id": "job1", "campaign_id": "mine", "attempts": 1,
                     "payload_json": {"source_asset_ids": [], "revision_asset_id": "edit", "requirements": []}}]
    assert worker.process_one_job(client) is True
    name, params = client.rpcs[-1]
    assert name == "finish_failed_verification_run" and params["permanent"] is True and "outside its campaign" in params["error_text"]


def test_transient_error_is_retried_not_failed(monkeypatch):
    client = FakeClient({"assets": [{"id": "edit", "campaign_id": "c", "object_path": "/missing.mp4", "original_name": "e.mp4"}]})
    client.claim = [{"id": "job1", "campaign_id": "c", "attempts": 1,
                     "payload_json": {"source_asset_ids": [], "revision_asset_id": "edit", "requirements": []}}]
    monkeypatch.setattr(worker.CutGuardCoordinator, "analyze", lambda *a, **k: (_ for _ in ()).throw(OSError("disk hiccup")))
    worker.process_one_job(client)
    assert client.rpcs[-1][1]["permanent"] is False


def test_worker_loop_keeps_running_after_errors(monkeypatch):
    client = FakeClient()
    calls = []
    monkeypatch.setattr(worker, "load_visual_model", lambda: None)
    monkeypatch.setattr(worker, "purge_expired_media", lambda c: (_ for _ in ()).throw(RuntimeError("network down")))
    monkeypatch.setattr(worker, "process_one_job", lambda c, e: calls.append(1) or False)
    worker.main(client=client, iterations=3, sleep=lambda s: None)  # must not raise
    assert len(calls) == 3  # the sweep error did not stop job polling on any loop


def test_worker_refuses_to_start_without_clip(monkeypatch):
    from video_engine import visual_embeddings
    monkeypatch.setattr(visual_embeddings.ClipRetriever, "__init__", lambda self: (_ for _ in ()).throw(visual_embeddings.ModelUnavailable("no weights")))
    monkeypatch.delenv("CUTGUARD_ALLOW_NO_CLIP", raising=False)
    with pytest.raises(SystemExit, match="Refusing to start"):
        worker.load_visual_model()


def test_local_store_can_delete_expired_edit_that_has_a_revision(tmp_path):
    store = ProductStore(tmp_path / "beta.sqlite3")
    creator = store.accept_invite("c@example.test", store.create_invite("c@example.test"), "long-safe-password")
    cid = store.create_campaign(creator, "Launch")
    edit = store.add_asset(creator, cid, "EDIT", "x.mp4", "x.mp4", "e" * 64, 10, "2000-01-01T00:00:00+00:00")
    revision = store.create_revision(creator, cid, edit)
    job = store.start_job(creator, cid, revision)
    assert [a["id"] for a in store.expired_assets_for(creator)] == [edit]
    store.delete_asset(creator, edit)  # previously: sqlite3.IntegrityError (FOREIGN KEY constraint failed)
    assert store.assets_for(creator, cid) == [] and store.revisions_for(creator, cid) == []
    other = store.accept_invite("o@example.test", store.create_invite("o@example.test"), "long-safe-password")
    store.delete_asset(other, "anything")  # deleting someone else's asset is a no-op
