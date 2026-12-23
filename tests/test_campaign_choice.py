"""After sign-in no campaign opens by itself: the creator chooses one (or creates one)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

DRIVER = r'''
import sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import config
from product.store import ProductStore
from streamlit.testing.v1 import AppTest

store = ProductStore(config.STORAGE / "private_beta.sqlite3")
code = store.create_invite("creator@example.com")
user_id = store.accept_invite("creator@example.com", code, "a-long-test-password")
first = store.create_campaign(user_id, "Cafe A")
second = store.create_campaign(user_id, "Bakery B")

at = AppTest.from_file(str(Path.cwd() / "app.py"), default_timeout=120)
at.session_state["beta_user"] = {"id": user_id, "email": "creator@example.com"}
at.run()
box = at.sidebar.selectbox[0]
print("SELECTED", box.value)
print("PLACEHOLDER", box.placeholder)
print("INFO", [i.value for i in at.info])
print("STEPS_SHOWN", len(at.get("segmented_control")) > 0)
print("CAMPAIGN_ID", at.session_state["campaign_id"] if "campaign_id" in at.session_state else None)
box.set_value(second).run()
print("AFTER_PICK", at.session_state["campaign_id"] == second, any("Choose a campaign" in i.value for i in at.info), len(at.get("segmented_control")) > 0)
print("CAMPAIGNS_UNCHANGED", sorted(c["name"] for c in store.campaigns_for(user_id)))
print("ERRORS", [e.value for e in at.exception])
'''


@pytest.mark.skipif(pytest.importorskip("streamlit") is None, reason="streamlit not installed")
def test_no_campaign_opens_until_the_creator_chooses(tmp_path):
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "1", "CUTGUARD_STORE_BACKEND": "local", "CUTGUARD_OBJECT_STORE": "local",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_CACHE_DIR": str(tmp_path / "cache"),
           "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs"), "CUTGUARD_LOCK_DIR": str(tmp_path / "locks"), "OPENAI_API_KEY": ""}
    script = tmp_path / "drive.py"
    script.write_text(DRIVER)
    done = subprocess.run([sys.executable, str(script)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    out = done.stdout + done.stderr
    assert "SELECTED None" in out, out
    assert "PLACEHOLDER Choose a campaign…" in out, out
    assert "Choose a campaign in the sidebar, or create a new one." in out, out
    assert "STEPS_SHOWN False" in out and "CAMPAIGN_ID None" in out, out
    assert "AFTER_PICK True False True" in out, out
    assert "CAMPAIGNS_UNCHANGED ['Bakery B', 'Cafe A']" in out, out
    assert "ERRORS []" in out, out
