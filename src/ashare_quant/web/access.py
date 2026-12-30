"""Verify externally routed requests against the configured Access application."""

import os
import re
import threading
import time

import jwt


class Access:
    def __init__(self):
        team = os.getenv("CF_ACCESS_TEAM", "").strip()
        self.audience = os.getenv("CF_ACCESS_AUD", "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", team) or not self.audience:
            raise ValueError("--public-host 需要配置 CF_ACCESS_TEAM（团队子域名前缀）和 CF_ACCESS_AUD")
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.client = jwt.PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=5)
        self.lock = threading.Lock()
        self.keys = {}
        self.refresh_at = 0

    def valid(self, token):
        if not token or len(token) > 16384:
            return False
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return False
            # Do not let arbitrary key IDs force an upstream fetch for each request.
            with self.lock:
                now = time.monotonic()
                if now >= self.refresh_at:
                    self.keys = {}
                    self.refresh_at = now + 10
                    keys = self.client.get_signing_keys(refresh=True)
                    self.keys = {k.key_id: k.key for k in keys if k.key_type == "RSA"}
                    self.refresh_at = now + 300
                key = self.keys.get(kid)
            if key is None:
                return False
            jwt.decode(token, key, algorithms=["RS256"], audience=self.audience, issuer=self.issuer,
                       options={"require": ["aud", "iss", "exp"]})
            return True
        except (jwt.PyJWTError, ValueError, TypeError, OSError, OverflowError, RecursionError):
            return False
