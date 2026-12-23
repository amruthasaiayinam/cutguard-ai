"""The real Streamlit app, signed in through a stand-in Supabase client.

Reproduces a production bug: the app built a new SupabaseStore on every
Streamlit rerun, so the client that performed sign-in was thrown away and the
next screen failed with "Your secure session does not own this workspace".
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DRIVER = textwrap.dedent('''
    import os, sys, types
    sys.path.insert(0, os.getcwd())
    from types import SimpleNamespace as NS

    class Query:
        def __init__(self, client, table): self.client, self.table = client, table
        def __getattr__(self, name): return lambda *a, **k: self
        def execute(self):
            self.client.calls.append((self.table, self.client.signed_in))
            return NS(data=[])

    class Auth:
        def __init__(self, client): self.client = client
        def sign_in_with_password(self, creds):
            self.client.signed_in = True
            return NS(user=NS(id="user-1", email=creds["email"]), session=NS(access_token="a", refresh_token="r"))
        def get_session(self): return NS(access_token="a", refresh_token="r") if self.client.signed_in else None
        def set_session(self, a, r):
            self.client.signed_in = True
            return NS(user=NS(id="user-1", email="creator@example.test"))
        def sign_out(self): self.client.signed_in = False

    class Client:
        created = 0
        def __init__(self):
            Client.created += 1; self.signed_in = False; self.calls = []; self.auth = Auth(self)
        def table(self, name): return Query(self, name)
        def rpc(self, *a, **k): return NS(execute=lambda: NS(data=0))

    fake = types.ModuleType("supabase"); fake.create_client = lambda url, key: Client()
    sys.modules["supabase"] = fake

    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=60)
    at.run()
    at.text_input(key=None) if False else None
    email = next(t for t in at.text_input if t.label == "Email")
    password = next(t for t in at.text_input if t.label == "Password")
    email.input("creator@example.test"); password.input("not-a-real-password")
    next(b for b in at.button if b.label == "Sign in").click().run()
    at.run()  # a further interaction, as when the creator clicks anything
    print("EXCEPTION:", [e.value for e in at.exception] if at.exception else None)
    print("SIGNED_IN_CAPTION:", any("Signed in as creator@example.test" in c.value for c in at.caption))
    print("CLIENTS_CREATED:", Client.created)
    other = AppTest.from_file(os.path.join(os.getcwd(), "app.py"), default_timeout=60)
    other.run()
    print("OTHER_SESSION_SEES_LOGIN:", any(b.label == "Sign in" for b in other.button) and not any("Signed in as" in c.value for c in other.caption))
''')


def run_driver(tmp_path: Path) -> str:
    env = {**os.environ, "CUTGUARD_PRIVATE_BETA": "1", "CUTGUARD_STORE_BACKEND": "supabase", "CUTGUARD_OBJECT_STORE": "local",
           "SUPABASE_URL": "https://example.invalid", "SUPABASE_ANON_KEY": "test-anon-key", "OPENAI_API_KEY": "",
           "CUTGUARD_STORAGE_DIR": str(tmp_path / "storage"), "CUTGUARD_CACHE_DIR": str(tmp_path / "cache"),
           "CUTGUARD_OUTPUT_DIR": str(tmp_path / "outputs")}
    script = tmp_path / "drive_supabase_app.py"
    script.write_text(DRIVER)
    done = subprocess.run([sys.executable, str(script)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    return done.stdout + done.stderr


def test_signed_in_creator_stays_signed_in_across_reruns(tmp_path):
    output = run_driver(tmp_path)
    assert "EXCEPTION: None" in output, output
    assert "SIGNED_IN_CAPTION: True" in output, output
    assert "CLIENTS_CREATED: 1" in output, output  # one client per browser session
    # A second browser session gets its own client and is not signed in.
    assert "OTHER_SESSION_SEES_LOGIN: True" in output, output
