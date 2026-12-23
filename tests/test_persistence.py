"""Interruption-safe media saving (product/persistence.py) on the real SQLite store."""
from pathlib import Path

import pytest

from product.persistence import persist_media
from product.store import ProductStore


class FakeR2:
    """Records uploads; keys follow the real R2 tenant layout."""
    def __init__(self): self.puts = []
    object_key = staticmethod(lambda owner, campaign, asset, name: f"private/{owner}/{campaign}/{asset}/{name}")
    def put_file(self, key, path):
        self.puts.append(key); return f"r2://cutguard-private-beta/{key}"


@pytest.fixture
def setup(tmp_path):
    store = ProductStore(tmp_path / "beta.sqlite3")
    creator = store.accept_invite("c@example.test", store.create_invite("c@example.test"), "long-safe-password")
    campaign = store.create_campaign(creator, "Launch")
    clip = tmp_path / "clip.mov"; clip.write_bytes(b"video")
    return store, creator, campaign, clip


def save(store, r2, creator, campaign, clip, digest="d" * 64):
    return persist_media(store, r2, owner_id=creator, campaign_id=campaign, kind="RAW", path=clip, original_name="clip.mov",
                         size=5, digest=digest, expires_at=None, remote=True)


def test_saving_the_same_file_twice_keeps_one_row_and_one_upload(setup):
    store, creator, campaign, clip = setup
    r2 = FakeR2()
    first, created = save(store, r2, creator, campaign, clip)
    again, created_again = save(store, r2, creator, campaign, clip)
    assert (created, created_again) == (True, False) and first == again
    rows = store.assets_for(creator, campaign, "RAW")
    assert len(rows) == 1 and rows[0]["object_path"].startswith("r2://cutguard-private-beta/private/") and len(r2.puts) == 1


def test_interruption_before_the_row_is_written_leaves_no_half_saved_row(setup, monkeypatch):
    store, creator, campaign, clip = setup
    r2 = FakeR2()
    real_add = store.add_asset
    monkeypatch.setattr(store, "add_asset", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt("rerun")))
    with pytest.raises(KeyboardInterrupt):
        save(store, r2, creator, campaign, clip)
    assert store.assets_for(creator, campaign, "RAW") == []          # nothing half-saved
    monkeypatch.setattr(store, "add_asset", real_add)
    save(store, r2, creator, campaign, clip)                           # the next run completes it
    rows = store.assets_for(creator, campaign, "RAW")
    assert len(rows) == 1 and rows[0]["object_path"].startswith("r2://")
    assert r2.puts[0] == r2.puts[1]                                    # same key: overwrite, not a second object


def test_rows_left_by_the_old_bug_are_not_reused_in_r2_mode(setup):
    store, creator, campaign, clip = setup
    store.add_asset(creator, campaign, "RAW", str(clip), "clip.mov", "d" * 64, 5)   # old half-saved row (local path)
    asset_id, created = save(store, FakeR2(), creator, campaign, clip)
    assert created and store.assets_for(creator, campaign, "RAW")[-1]["id"] == asset_id
    assert store.assets_for(creator, campaign, "RAW")[-1]["object_path"].startswith("r2://")
