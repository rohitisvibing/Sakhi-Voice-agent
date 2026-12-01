"""Signed, conversation-bound tokens for the page Sakhi's meeting bot opens.

token = <conversation_id>.<expiry>.<hmac>. Reusable until it expires, because the page
reconnects during a long meeting; which server speaks is decided by the lease, not the token.
"""

import hashlib
import hmac
import time


def _sig(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), f"meet.{body}".encode(), hashlib.sha256).hexdigest()[:40]


def make(secret: str, conversation_id: str, ttl_s: int) -> str:
    body = f"{conversation_id}.{int(time.time()) + ttl_s}"
    return f"{body}.{_sig(secret, body)}"


def check(secret: str, token: str | None) -> str | None:
    """The conversation id, if the token is genuine and unexpired."""
    parts = (token or "").split(".")
    if not secret or len(parts) != 3:
        return None
    conv, exp, sig = parts
    if not hmac.compare_digest(sig.encode(), _sig(secret, f"{conv}.{exp}").encode()):
        return None
    return conv if exp.isdigit() and int(exp) >= time.time() else None
