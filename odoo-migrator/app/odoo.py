"""Minimal client for the Odoo 19 JSON-2 external API.

Docs: https://www.odoo.com/documentation/19.0/developer/reference/external_api.html
Every call is:  POST {url}/json/2/{model}/{method}  with a JSON body of named
arguments, `Authorization: bearer <api key>` and `X-Odoo-Database: <db>`.
"""
import ipaddress
import os
import socket
from urllib.parse import urlparse

import requests


class OdooError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _allow_private() -> bool:
    return os.getenv("ALLOW_PRIVATE_URLS", "").lower() in ("1", "true", "yes")


def validate_url(url: str) -> str:
    """Normalise the URL and block SSRF targets (private/loopback addresses).

    Set ALLOW_PRIVATE_URLS=true to work against a local Odoo (http://localhost:8069).
    """
    p = urlparse((url or "").strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise OdooError("Enter a full URL, for example https://mycompany.odoo.com")
    if not _allow_private():
        if p.scheme != "https":
            raise OdooError("The Odoo URL must use https.")
        try:
            infos = socket.getaddrinfo(p.hostname, p.port or 443)
        except socket.gaierror:
            raise OdooError("Could not resolve that host name.")
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise OdooError("That address points to a private network, which is blocked.")
    return f"{p.scheme}://{p.netloc}"


class OdooClient:
    def __init__(self, url: str, db: str, api_key: str, timeout: int = 120):
        self.base = validate_url(url)
        self.timeout = timeout
        self.headers = {
            "Authorization": f"bearer {api_key}",
            "X-Odoo-Database": db,
            "Content-Type": "application/json",
            "User-Agent": "odoo-import-assistant",
        }

    def call(self, model: str, method: str, **kwargs):
        url = f"{self.base}/json/2/{model}/{method}"
        try:
            r = requests.post(url, json=kwargs, headers=self.headers,
                              timeout=self.timeout, allow_redirects=False)
        except requests.RequestException as e:
            raise OdooError(f"Could not reach Odoo ({e.__class__.__name__}).")
        if 300 <= r.status_code < 400:
            raise OdooError("Odoo redirected the request. Check the URL (use the final https address).", r.status_code)
        if r.status_code == 401:
            raise OdooError("Odoo rejected the API key or database name.", 401)
        if r.status_code == 404:
            raise OdooError("API endpoint not found. This tool only supports Odoo 19 (JSON-2 API).", 404)
        if r.status_code >= 400:
            try:
                body = r.json()
                msg = body.get("message") or body.get("name") or r.text[:300]
            except ValueError:
                msg = r.text[:300]
            raise OdooError(msg, r.status_code)
        return r.json()
