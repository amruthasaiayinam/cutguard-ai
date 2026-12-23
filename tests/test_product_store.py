from product.store import ProductStore


def test_invite_auth_and_workspace_isolation(tmp_path):
    store = ProductStore(tmp_path / "beta.sqlite3")
    invite_a = store.create_invite("a@example.test")
    invite_b = store.create_invite("b@example.test")
    alice = store.accept_invite("a@example.test", invite_a, "long-safe-password-a")
    bob = store.accept_invite("b@example.test", invite_b, "long-safe-password-b")
    campaign = store.create_campaign(alice, "Alice campaign")
    assert store.authenticate("a@example.test", "long-safe-password-a")["id"] == alice
    assert store.campaign_for(bob, campaign) is None
    try:
        store.add_asset(bob, campaign, "RAW", "private/a.mov", "a.mov", "a" * 64, 10)
        assert False, "cross-workspace asset insertion must fail"
    except PermissionError:
        pass


def test_campaign_accepts_multiple_raw_assets_and_revisions(tmp_path):
    store = ProductStore(tmp_path / "beta.sqlite3")
    invite = store.create_invite("creator@example.test")
    creator = store.accept_invite("creator@example.test", invite, "long-safe-password-c")
    campaign = store.create_campaign(creator, "Launch")
    raw_ids = [store.add_asset(creator, campaign, "RAW", f"private/{n}.mov", f"{n}.mov", str(n) * 64, n) for n in range(1, 4)]
    edit = store.add_asset(creator, campaign, "EDIT", "private/edit.mov", "edit.mov", "e" * 64, 20)
    revision = store.create_revision(creator, campaign, edit)
    store.approve_baseline(creator, campaign, revision)
    assert len(store.assets_for(creator, campaign, "RAW")) == 3
    assert store.revisions_for(creator, campaign)[0]["id"] == revision
    assert store.baseline_for(creator, campaign)["id"] == revision
