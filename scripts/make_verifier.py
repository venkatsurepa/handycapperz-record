"""Make a random password for ev_record_anchor and its SCRAM-SHA-256 verifier.

Run it on your own computer, once. It prints two lines:
  PASSWORD: ...           goes into the GitHub secret RECORD_DB_PASSWORD, and nowhere else;
  ALTER ROLE ... '...';   goes into the Supabase SQL editor. It holds only the verifier, never the password.
Do not paste either line into a chat, an issue or git. Close the window afterwards.
"""
import base64
import hashlib
import hmac
import os
import secrets

pw = secrets.token_urlsafe(32)
salt = os.urandom(16)
it = 4096
s = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, it)
ck = hmac.new(s, b"Client Key", "sha256").digest()
sk = hmac.new(s, b"Server Key", "sha256").digest()


def b(x):
    return base64.b64encode(x).decode()


print("PASSWORD:", pw)
print(f"ALTER ROLE ev_record_anchor WITH LOGIN PASSWORD 'SCRAM-SHA-256${it}:{b(salt)}${b(hashlib.sha256(ck).digest())}:{b(sk)}';")
