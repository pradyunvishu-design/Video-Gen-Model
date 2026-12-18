"""Single-attempt HTTPS for the local starter. No ambient session, proxies or redirect following.

Public address pinning is shared in design with the pipeline's public-source
fetcher. Signed object transfers never use the authenticated API connection.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import quote, urlsplit, urlunsplit

from .setup import Problem, Settings

MAX_URL_LENGTH = 8192
MAX_DOWNLOAD_BYTES = 100 * 1024 * 1024
API = "https://api.magichour.ai/v1/"
MODEL = "ltx-2.5"
SECONDS = 4
RESOLUTION = "480p"
ESTIMATE = 96  # Historical test estimate, not a current quote.
TEXT_FREE = "\nRender only text-free animation. No text, captions, labels, letters, numbers, logos, or watermarks."


def _is_public(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        # Include special allocations misclassified by older Python releases.
        return not any(ip in ipaddress.ip_network(cidr) for cidr in ("192.0.0.0/24", "192.88.99.0/24"))
    # Deliberately support only native global-unicast IPv6. Reject translation,
    # tunnelling and embedded IPv4, even when the outside address looks global.
    return (
        ip in ipaddress.ip_network("2000::/3")
        and ip not in ipaddress.ip_network("2001::/23")
        and ip.sixtofour is None
        and ip.teredo is None
        and ip.ipv4_mapped is None
        and ((int(ip) >> 32) & 0xFFFFFFFF) not in {0x00005EFE, 0x02005EFE}
    )


def normalize_url(url: str) -> str:
    """Return a syntactically canonical HTTPS URL; DNS is checked on fetch."""
    if (
        not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH
        or any(ord(c) <= 32 or ord(c) == 127 for c in url) or "#" in url or "\\" in url
        or re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|20|7f|5c)", url, re.I)
    ):
        raise ValueError("Invalid public HTTPS URL.")
    try:
        parts = urlsplit(url)
        if (parts.scheme.lower() != "https" or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.port not in {None, 443} or parts.netloc.endswith(":")):
            raise ValueError
        host = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
        if "%" in host:
            raise ValueError
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or not all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError from None
        else:
            if not _is_public(host):
                raise ValueError("Source must use a public Internet address.")
            host = f"[{literal.compressed}]" if literal.version == 6 else literal.compressed
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        query = quote(parts.query, safe="/%?:@!$&'()*+,;=-._~")
        result = urlunsplit(("https", host, path, query, ""))
        if len(result) > MAX_URL_LENGTH:
            raise ValueError
        return result
    except ValueError:
        raise
    except (ValueError, UnicodeError):
        raise ValueError("Invalid public HTTPS URL.") from None


def _resolve_public(host: str) -> tuple:
    results = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    if not results or any(
        family not in {socket.AF_INET, socket.AF_INET6} or not _is_public(sockaddr[0])
        for family, _, _, _, sockaddr in results
    ):
        raise ValueError("Source must resolve only to public Internet addresses.")
    family, _, _, _, sockaddr = results[0]
    # Do not carry resolver-provided ports, flowinfo or scope IDs into transport.
    pinned = (sockaddr[0], 443, 0, 0) if family == socket.AF_INET6 else (sockaddr[0], 443)
    return family, pinned


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, address: tuple, timeout: float):
        context = ssl.create_default_context()
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        super().__init__(host, port=443, timeout=timeout, context=context)
        self._address = address

    def connect(self):
        family, sockaddr = self._address
        raw = socket.socket(family, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        try:
            raw.settimeout(self.timeout)
            raw.connect(sockaddr)  # Numeric address: absolutely no second DNS lookup.
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _transfer(method, url, *, key=None, body=None, limit=256 * 1024):
    """One request only. No cookies, automatic authentication, retries or redirects."""
    if key is not None and not url.startswith(API):
        raise ValueError
    parts = urlsplit(normalize_url(url))
    headers = {"Connection": "close", "Accept-Encoding": "identity"}
    if key is not None:
        headers.update({"Authorization": "Bearer " + key, "Content-Type": "application/json"})
    deadline = time.monotonic() + 90
    conn = _PinnedHTTPSConnection(parts.hostname, _resolve_public(parts.hostname), 20)
    try:
        if time.monotonic() >= deadline:
            raise TimeoutError
        conn.request(method, parts.path + ("?" + parts.query if parts.query else ""), body=body, headers=headers)
        with conn.getresponse() as reply:
            if not 200 <= reply.status < 300:
                # Even 4xx/5xx do not prove the absence of billing.
                raise ValueError
            length = reply.getheader("Content-Length")
            encoding = reply.getheader("Content-Encoding", "identity").strip().lower()
            transfer = reply.getheader("Transfer-Encoding", "").strip().lower()
            if (encoding != "identity" or transfer not in ("", "chunked") or
                    (length is not None and
                     (transfer or not re.fullmatch("[0-9]{1,12}", length) or int(length) > limit))):
                raise ValueError
            data = bytearray()
            while time.monotonic() < deadline:
                chunk = reply.read1(min(65536, limit + 1 - len(data)))
                if not chunk:
                    if length is not None and len(data) != int(length):
                        raise ValueError
                    return bytes(data)
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError
            raise TimeoutError
    finally:
        conn.close()


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise Problem("Invalid Magic Hour project identifier.")
    return value


def _asset(value):
    if (not isinstance(value, str) or len(value) > 2000
            or not re.fullmatch(r"api-assets/[A-Za-z0-9_./-]+", value)
            or any(part in ("", ".", "..") for part in value.split("/"))):
        raise ValueError
    return value


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


@dataclass(frozen=True)
class MagicHour:
    """Private transport: the caller owns authorization, the lock and the durable ledger."""
    key: str = field(repr=False)

    def __post_init__(self):
        Settings(magic_hour_key=self.key).validate_animation()

    def _api(self, path, payload=None):
        try:
            body = json.dumps(payload, allow_nan=False).encode() if payload is not None else None
            raw = _transfer("GET" if body is None else "POST", API + path, key=self.key, body=body)
            value = json.loads(raw, object_pairs_hook=_unique)
            if not isinstance(value, dict) or self.key in json.dumps(value):
                raise ValueError
            return value
        except Exception:
            raise Problem("Magic Hour request or response unavailable. Check the local receipt.") from None

    def balance(self):
        return self._api("account").get("credits")

    def upload(self, image, extension):
        try:
            item, = self._api("files/upload-urls", {"items": [{"type": "image", "extension": extension}]})["items"]
            asset = _asset(item["file_path"])
            _transfer("PUT", item["upload_url"], body=image)
            return asset
        except Exception:
            raise Problem("Magic Hour image upload not confirmed. Check the local receipt.") from None

    def create(self, asset, action, seconds):
        if type(seconds) is not int or seconds != SECONDS:
            raise Problem("This animation requires exactly four seconds.")
        return self._api("image-to-video", {
            "name": "Starter illustration", "end_seconds": seconds, "model": MODEL,
            "resolution": RESOLUTION, "audio": False, "style": {"prompt": action + TEXT_FREE},
            "assets": {"image_file_path": _asset(asset)},
        })

    def poll(self, project_id):
        return self._api("video-projects/" + safe_id(project_id))

    def download(self, metadata):
        try:
            items = metadata["downloads"]
            if not isinstance(items, list) or not 1 <= len(items) <= 16:
                raise ValueError
            data = _transfer("GET", items[0]["url"], limit=MAX_DOWNLOAD_BYTES)
            if not data:
                raise ValueError
            return data
        except Exception:
            raise Problem("Animation download failed. Collect the same project; do not resubmit.") from None
