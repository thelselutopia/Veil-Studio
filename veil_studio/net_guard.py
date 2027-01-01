"""Bounded provider transport. Keep the original host for TLS and pin the socket."""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import re
import socket
import tempfile
from typing import Sequence
import urllib.error
import urllib.parse
import urllib.request as request


class NetworkPolicyError(ValueError):
    pass


def _address(value):
    ip = ipaddress.ip_address(value)
    return getattr(ip, "ipv4_mapped", None) or ip


_METADATA_IPS = {ipaddress.ip_address(ip) for ip in ("fd00:ec2::254", "100.100.100.200")}


def _check_ip(value, local, private):
    ip = _address(value)
    if (ip in _METADATA_IPS or ip.is_link_local or ip.is_multicast or ip.is_unspecified
            or (ip.version == 4 and int(ip) < 1 << 24)
            or (local and not ip.is_loopback)
            or (not local and not private and not ip.is_global)):
        raise NetworkPolicyError("Disallowed network address")


def check_url(url, private=False, hosts=None):
    """Static checks for offline settings edits. Transport also checks DNS."""
    if not isinstance(url, str) or re.search(r'[\s\x00-\x1f\x7f\\]', url):
        raise NetworkPolicyError("Invalid URL")
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise NetworkPolicyError("Invalid URL") from None
    local = host in ("localhost", "127.0.0.1", "::1")
    if (not host or host.rstrip(".") == "metadata.google.internal"
            or parts.username is not None or "%" in host or port == 0
            or parts.scheme not in ("http", "https")
            or (parts.scheme == "http" and not (local or private))
            or (hosts is not None and host not in {h.lower() for h in hosts})):
        raise NetworkPolicyError("Disallowed URL")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                   for label in host.rstrip(".").split(".")):
            raise NetworkPolicyError("Invalid hostname")
    else:
        _check_ip(literal, local, private)
    return host, port or (443 if parts.scheme == "https" else 80), local


def _resolve(url, private, hosts):
    host, port, local = check_url(url, private, hosts)
    try:
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise NetworkPolicyError("Cannot resolve provider host") from None
    if not addresses:
        raise NetworkPolicyError("No provider address")
    for *_, addr in addresses:
        _check_ip(addr[0], local, private)
    return addresses


def validate_outbound_url(url: str, *, allow_private_network: bool = False,
                          allowed_hosts: Sequence[str] | None = None) -> str:
    _resolve(url, allow_private_network, allowed_hosts)
    return url


class _Transport(request.HTTPHandler, request.HTTPSHandler):
    def do_open(self, factory, req, **kwargs):
        def pinned(*args, **options):
            conn = factory(*args, **options)

            def connect(address, timeout, source_address):
                last = None
                for family, kind, proto, _, target in req.addresses:
                    sock = socket.socket(family, kind, proto)
                    try:
                        sock.settimeout(timeout)
                        sock.connect(target)
                        return sock
                    except OSError as exc:
                        sock.close()
                        last = exc
                raise last

            conn._create_connection = connect
            return conn

        return super().do_open(pinned, req, **kwargs)


class _Redirect(request.HTTPRedirectHandler):
    def __init__(self, private, hosts):
        self.private, self.hosts = private, hosts
        self.hops = 0
        self.public_seen = False

    def prepare(self, req):
        req.addresses = _resolve(req.full_url, self.private, self.hosts)
        # Use the pinned DNS results, including mixed answers and later hops.
        public = [_address(addr[0]).is_global for *_, addr in req.addresses]
        if self.public_seen and not all(public):
            raise NetworkPolicyError("Public redirect to non-public address")
        self.public_seen |= any(public)
        return req

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.hops += 1
        if self.hops > 5:
            raise NetworkPolicyError("Too many redirects")
        return self.prepare(super().redirect_request(req, fp, code, msg, headers, newurl))

    def http_error_302(self, req, fp, code, msg, headers):
        # urllib's default handler drains an unbounded redirect body.
        fp.close()
        target = headers.get("Location") or headers.get("URI")
        if not target:
            raise NetworkPolicyError("Missing redirect location")
        url = urllib.parse.urljoin(req.full_url, target)
        follow = self.redirect_request(req, fp, code, msg, headers, url)
        return self.parent.open(follow, timeout=req.timeout)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _open(url, method, headers, sensitive, body, timeout, private, hosts):
    redirects = _Redirect(private, hosts)
    check_url(url, private, hosts)
    req = request.Request(url, data=body, method=method)
    for key, value in (headers or {}).items():
        if key.lower() in {"authorization", "cookie", "proxy-authorization", "xi-api-key",
                           "x-goog-api-key", "x-api-key"}:
            req.add_unredirected_header(key, value)
        else:
            req.add_header(key, value)
    for key, value in (sensitive or {}).items():
        req.add_unredirected_header(key, value)
    opener = request.build_opener(request.ProxyHandler({}), _Transport(), redirects)
    try:
        return opener.open(redirects.prepare(req), timeout=timeout)
    except urllib.error.HTTPError as exc:
        return exc


def _chunks(response, remaining):
    if remaining < 0:
        raise NetworkPolicyError("Invalid byte limit")
    while chunk := response.read(min(65536, remaining + 1)):
        remaining -= len(chunk)
        if remaining < 0:
            raise NetworkPolicyError("Response exceeds byte limit")
        yield chunk


def safe_http_request(url: str, *, method: str = "GET", headers: dict[str, str] | None = None,
                      unredirected_headers: dict[str, str] | None = None, body: bytes | None = None,
                      timeout: float = 30.0, max_bytes: int = 25 * 1024 * 1024,
                      allow_private_network: bool = False,
                      allowed_hosts: Sequence[str] | None = None,
                      error_limit: int | None = None) -> tuple[int, dict[str, str], bytes]:
    with _open(url, method, headers, unredirected_headers, body, timeout,
               allow_private_network, allowed_hosts) as response:
        if error_limit is not None and not 200 <= response.status < 300:
            limit = min(max_bytes, error_limit)
            data = response.read(limit)
            # A full buffer may be truncated. Never show a partial diagnostic.
            return response.status, dict(response.headers), data if len(data) < limit else b""
        return response.status, dict(response.headers), b"".join(_chunks(response, max_bytes))


def _kind(data):
    for prefix, kind in ((b'\x89PNG\r\n\x1a\n', 'png'), (b'\xff\xd8\xff', 'jpeg'),
                         (b'\x1aE\xdf\xa3', 'webm'), (b'OggS', 'ogg'), (b'ID3', 'mp3')):
        if data.startswith(prefix):
            return kind
    if data.startswith(b'RIFF'):
        return {b'WEBP': 'webp', b'WAVE': 'wav'}.get(data[8:12])
    if data[4:8] == b'ftyp':
        return 'mp4'
    if len(data) >= 3 and data[0] == 255 and data[1] & 0xe6 == 0xe2:
        return 'mp3'


def safe_download_media(url: str, dest: Path, *, headers: dict[str, str] | None = None,
                        unredirected_headers: dict[str, str] | None = None, timeout: float = 120.0,
                        max_bytes: int = 250 * 1024 * 1024, allow_private_network: bool = False,
                        allowed_hosts: Sequence[str] | None = None,
                        allowed_kinds: Sequence[str] | None = None) -> Path:
    tmp = None
    try:
        with _open(url, "GET", headers, unredirected_headers, None, timeout,
                   allow_private_network, allowed_hosts) as response:
            if not 200 <= response.status < 300:
                raise NetworkPolicyError(f"Download failed ({response.status})")
            with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as out:
                tmp = Path(out.name)
                for chunk in _chunks(response, max_bytes):
                    out.write(chunk)
                out.seek(0)
                kind = _kind(out.read(16))
                group = {"png": "image", "jpeg": "image", "webp": "image",
                         "webm": "video", "mp4": "video"}.get(kind, "audio")
                if not kind or (allowed_kinds is not None and not any(
                        k.lower().lstrip(".").replace("jpg", "jpeg") in (kind, group, f"{group}/{kind}")
                        for k in allowed_kinds)):
                    raise NetworkPolicyError("Unexpected media format")
        os.replace(tmp, dest)
        return dest
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)
