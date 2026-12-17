"""Stdlib HTTP client for eno-service. Keeps the lib package httpx-free."""

import ipaddress
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _should_bypass_proxy(url: str) -> bool:
    """Bypass ambient HTTP(S)_PROXY for loopback and RFC 2606 `.invalid` hosts."""
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "invalid") or host.endswith((".localhost", ".invalid")):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ClientError(Exception):
    pass


class EnoClient:
    def __init__(self, base_url: str, *, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            qs = urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None},
                doseq=True,
            )
            url += "?" + qs
        req = urllib.request.Request(url, method="GET")
        return self._send(req)

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        data = json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method="POST", headers={"Content-Type": "application/json"}
        )
        return self._send(req)

    def _send(self, req: urllib.request.Request) -> Any:
        try:
            if _should_bypass_proxy(req.full_url):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                ctx = opener.open(req, timeout=self.timeout)
            else:
                ctx = urllib.request.urlopen(req, timeout=self.timeout)
            with ctx as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                detail = json.load(e)
            except Exception:
                detail = e.read().decode("utf-8", errors="replace")
            if e.code == 404:
                return None
            raise ClientError(f"HTTP {e.code}: {detail}") from e
        except urllib.error.URLError as e:
            raise ClientError(f"unreachable: {e.reason}") from e
