"""Polite HTTP: identifies itself, waits between calls, and explains failures plainly."""
from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

USER_AGENT = "NepalMapPrototype/0.1 (personal, local use; python-urllib)"
GAP = 1.0  # seconds between calls to the same site
_last, _lock = {}, threading.Lock()


class NetError(Exception):
    pass


def _context():
    ctx = ssl.create_default_context()
    if not ctx.get_ca_certs():
        # Some Python installs on macOS come without certificates.
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except ImportError:
            ctx.load_default_certs()
    return ctx


def _wait(url):
    host = urllib.parse.urlsplit(url).netloc
    with _lock:
        wait = _last.get(host, 0) + GAP - time.monotonic()
        _last[host] = time.monotonic() + max(0, wait)
    if wait > 0:
        time.sleep(wait)
    return host


def public(url):
    """Only real internet addresses: links found online must not reach this computer or its network."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        return False
    try:
        found = {i[4][0] for i in socket.getaddrinfo(parts.hostname, 443, type=socket.SOCK_STREAM)}
        return bool(found) and all(ipaddress.ip_address(a.split("%")[0]).is_global for a in found)
    except (OSError, ValueError):
        return False


class _Careful(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not public(newurl):
            raise NetError("The link leads somewhere that isn't a public website")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def get_bytes(url, limit=6_000_000, timeout=30, kinds=("image/",)):
    """(content type, data) of a link found online."""
    if not public(url):
        raise NetError("Not a public https link")
    host = _wait(url)
    opener = urllib.request.build_opener(_Careful, urllib.request.HTTPSHandler(context=_context()))
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout) as r:
            kind = r.headers.get_content_type()
            if not kind.startswith(tuple(kinds)):
                raise NetError(f"{host} sent {kind}")
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise NetError(f"{host} answered {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise NetError(f"Couldn't reach {host}. ({getattr(e, 'reason', e)})") from e
    if len(data) > limit:
        raise NetError(f"{host} sent a file that is too big")
    return kind, data


ENDING = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif", "video/webm": ".webm",
          "video/ogg": ".ogv", "video/mp4": ".mp4", "application/ogg": ".ogv"}


def save(url, where, stem, limit):
    """Download a picture or clip straight to a folder: (path, size). Leaves nothing behind when it fails."""
    if not url or not public(url):
        raise NetError("Not a public https link")
    host = _wait(url)
    opener = urllib.request.build_opener(_Careful, urllib.request.HTTPSHandler(context=_context()))
    part = where / (stem + ".part")
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=60) as r, open(part, "wb") as f:
            kind = r.headers.get_content_type()
            if kind not in ENDING:
                raise NetError(f"{host} sent {kind}")
            size = 0
            while chunk := r.read(1 << 18):
                size += len(chunk)
                if size > limit:
                    raise NetError(f"{host} sent a file that is too big")
                f.write(chunk)
        out = where / (stem + ENDING[kind])
        part.replace(out)
        return out, size
    except urllib.error.HTTPError as e:
        raise NetError(f"{host} answered {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise NetError(f"Couldn't reach {host}. ({getattr(e, 'reason', e)})") from e
    finally:
        part.unlink(missing_ok=True)


_robots = {}


def allowed(url):
    """Does the site's robots.txt let programs read this page?"""
    parts = urllib.parse.urlsplit(url)
    if parts.netloc not in _robots:
        rules = urllib.robotparser.RobotFileParser()
        try:
            _, data = get_bytes(f"https://{parts.netloc}/robots.txt", 500_000, 15, ("text/",))
            rules.parse(data.decode("utf-8", "replace").splitlines())
        except NetError as e:
            if "answered 4" not in str(e) and "sent" not in str(e):
                return False  # couldn't check: don't assume
            rules.parse([])
        _robots[parts.netloc] = rules
    return _robots[parts.netloc].can_fetch(USER_AGENT, url)


def get_json(url, params=None, form=None, headers=None, timeout=30, body=None):
    """GET, or POST when `form` or `body` (sent as JSON) is given."""
    if params:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    host = _wait(url)
    data = None
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_context() if url.startswith("https") else None) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        hint = {401: "the key was refused", 403: "access was refused", 429: "too many requests, try again in a minute",
                504: "the server is busy, try again in a minute"}.get(e.code, "")
        raise NetError(f"{host} answered {e.code}" + (f": {hint}" if hint else "")) from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        if "CERTIFICATE_VERIFY_FAILED" in str(reason):
            raise NetError(f"Couldn't verify {host}. Run: python3 -m pip install certifi") from e
        raise NetError(f"Couldn't reach {host}. Check the internet connection. ({reason})") from e
    except ValueError as e:
        raise NetError(f"{host} sent something that isn't JSON") from e
