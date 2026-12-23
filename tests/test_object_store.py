from pathlib import Path

from product.object_store import LocalObjectStore, configured_object_store


def test_local_object_store_keeps_media_private_to_storage_root(tmp_path, monkeypatch):
    source = tmp_path / "clip.mov"
    source.write_bytes(b"cutguard")
    store = LocalObjectStore(tmp_path / "private")
    saved = store.put_file("private/user/campaign/asset/clip.mov", source)
    assert store.local_path(saved).read_bytes() == b"cutguard"
    assert store.signed_download_url(saved) == saved
    store.delete(saved)
    assert not Path(saved).exists()


def test_store_defaults_to_local(tmp_path, monkeypatch):
    monkeypatch.delenv("CUTGUARD_OBJECT_STORE", raising=False)
    assert isinstance(configured_object_store(tmp_path), LocalObjectStore)
