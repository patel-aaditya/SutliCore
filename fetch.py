"""HTTP fetching: deadlines, size caps, gzip, memory + disk cache, account sessions kept to one host."""
import gzip
import hashlib
import http.client
import http.cookiejar
import ipaddress
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import OrderedDict

import env  # noqa: F401  (reads .env before the settings below)

UA = os.environ.get("AGENT_SEARCH_UA", "Mozilla/5.0 (compatible; agent-search/1.0)")
CACHE_DIR = os.environ.get("AGENT_SEARCH_CACHE", os.path.join(os.path.dirname(os.path.abspath(__file__)), ".cache"))
ALLOW_LOCAL = os.environ.get("AGENT_SEARCH_ALLOW_LOCAL") == "1"
CONNECT_TIMEOUT, TOTAL_TIMEOUT, MAX_BYTES = 4.0, 8.0, 24_000_000
DISK_TTL, MEM_TTL = 6 * 3600, 900
TEST_SITE = re.compile(r"\.sites\.hack\.produck\.dev$", re.I)

_mem, _lock = OrderedDict(), threading.Lock()
_inflight = {}


class FetchError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Page:
    __slots__ = ("url", "final_url", "status", "headers", "body", "truncated", "at", "budget")

    def __init__(self, url, final_url, status, headers, body, truncated=False):
        self.url, self.final_url, self.status = url, final_url, status
        self.headers, self.body, self.truncated, self.at, self.budget = headers, body, truncated, time.time(), 0

    @property
    def ctype(self):
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def text(self):
        m = re.search(r"charset=[\"']?([\w-]+)", self.headers.get("content-type", ""), re.I) or \
            re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", self.body[:3000], re.I)
        enc = m.group(1) if m else "utf-8"
        enc = enc.decode("ascii", "ignore") if isinstance(enc, bytes) else enc
        for e in (enc, "utf-8"):
            try:
                return self.body.decode(e)
            except (LookupError, UnicodeDecodeError):
                continue
        return self.body.decode("utf-8", "replace")


def host_of(url):
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def clean_url(url):
    """Validated URL without fragment, with unsafe characters quoted."""
    if not isinstance(url, str) or len(url) > 8000:
        raise FetchError("unsupported", "url must be a string")
    p = urllib.parse.urlsplit(url.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise FetchError("unsupported", "Only http and https URLs are supported.")
    q = lambda s: urllib.parse.quote(s, safe="/%:=&?~#+!$,;'@()*[]|")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, q(p.path) or "/", q(p.query), ""))


def _check_host(url):
    """Pages can redirect or link anywhere: keep the engine off the private network."""
    if ALLOW_LOCAL:
        return
    host = host_of(url)
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise FetchError("not_found", f"Host {host} does not resolve.")
    for i in infos:
        if not ipaddress.ip_address(i[4][0].split("%")[0]).is_global:
            raise FetchError("blocked", "Refusing to fetch a private network address.")


class _Redirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 6

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_host(newurl)
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and host_of(newurl) != host_of(req.full_url):
            new.headers.pop("Cookie", None)
            new.unredirected_hdrs.pop("Cookie", None)
        return new


def _account_key(url, account):
    """Hash naming a session, or None when the account does not belong to this URL's host."""
    if not isinstance(account, dict):
        return None
    login = account.get("login_url") or ""
    host = host_of(url)
    if login:
        if host_of(urllib.parse.urljoin(url, login)) != host:
            return None
    elif not (TEST_SITE.search(host) or ALLOW_LOCAL):
        return None
    blob = json.dumps([host] + [str(account.get(k) or "") for k in ("username", "password", "login_url", "cookie")])
    return hashlib.sha256(blob.encode()).hexdigest()


_jars = {}


def _request(url, data=None, headers=None, jar=None, timeout=TOTAL_TIMEOUT, max_bytes=MAX_BYTES):
    deadline = time.monotonic() + timeout
    _check_host(url)
    handlers = [_Redirect()]
    if jar is not None:
        handlers.append(urllib.request.HTTPCookieProcessor(jar))
    opener = urllib.request.build_opener(*handlers)
    h = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
         "Accept-Language": "en", "Accept-Encoding": "gzip"}
    h.update(headers or {})
    contact = os.environ.get("SEC_CONTACT")             # sec.gov asks automated clients to declare one; opt-in only
    if contact and re.search(r"(?:^|\.)sec\.gov$", host_of(url)):
        h["User-Agent"] = f"agent-search/1.0 ({contact})"
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        try:
            r = opener.open(req, timeout=min(CONNECT_TIMEOUT if timeout <= TOTAL_TIMEOUT else 10, timeout))
        except urllib.error.HTTPError as e:
            r = e
        with r:
            chunks, size, truncated = [], 0, False
            while True:
                if time.monotonic() > deadline:
                    if not chunks:
                        raise FetchError("blocked", "The site took too long to answer.")
                    truncated = True
                    break
                b = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                if not b:
                    break
                chunks.append(b)
                size += len(b)
                if size > max_bytes:
                    truncated = True
                    break
            head = {k.lower(): v for k, v in r.headers.items()}
            body = b"".join(chunks)
            if head.get("content-encoding", "").lower() in ("gzip", "x-gzip", "deflate") or body[:2] == b"\x1f\x8b":
                try:
                    d = zlib.decompressobj(47)
                    body = d.decompress(body, MAX_BYTES * 2)
                except zlib.error:
                    pass
            return Page(url, r.geturl() or url, r.status if hasattr(r, "status") else r.code, head, body, truncated)
    except FetchError:
        raise
    except (TimeoutError, socket.timeout):
        raise FetchError("blocked", "The site took too long to answer.")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, socket.timeout)):
            raise FetchError("blocked", "The site took too long to answer.")
        raise FetchError("not_found", f"Could not reach {host_of(url)}.")
    except (OSError, http.client.HTTPException, ValueError):
        raise FetchError("blocked", f"The connection to {host_of(url)} failed.")


def _disk_path(url):
    return os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest() + ".gz")


def _disk_get(url):
    try:
        path = _disk_path(url)
        if time.time() - os.path.getmtime(path) > DISK_TTL:
            return None
        with gzip.open(path, "rb") as f:
            meta = json.loads(f.readline())
            return Page(url, meta["final"], meta["status"], meta["headers"], f.read())
    except (OSError, ValueError, KeyError, EOFError, zlib.error):
        return None


def _disk_put(page):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _disk_path(page.url)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}"
        keep = {k: v for k, v in page.headers.items() if k in ("content-type", "last-modified", "link")}
        with gzip.open(tmp, "wb", compresslevel=1) as f:
            f.write(json.dumps({"final": page.final_url, "status": page.status, "headers": keep}).encode() + b"\n")
            f.write(page.body)
        os.replace(tmp, path)
    except OSError:
        pass


def get(url, account=None, timeout=TOTAL_TIMEOUT, headers=None):
    """Fetch with cache. Raises FetchError on network failure; HTTP errors come back as a Page."""
    url = clean_url(url)
    akey = _account_key(url, account)
    key = (url, akey)
    with _lock:
        p = _mem.get(key)
        if p and time.time() - p.at < MEM_TTL and (not p.truncated or p.budget >= timeout):   # a partial copy serves equal or smaller budgets
            _mem.move_to_end(key)
            return p
        ev = _inflight.get(key)
        owner = ev is None
        if owner:
            ev = _inflight[key] = threading.Event()
    if not owner:
        ev.wait(timeout)
        with _lock:
            p = _mem.get(key)
        if p and (not p.truncated or p.budget >= timeout):
            return p
    try:
        cacheable = akey is None and not TEST_SITE.search(host_of(url)) and not ALLOW_LOCAL
        page = _disk_get(url) if cacheable else None
        if page is None:
            if akey is None:
                page = _request(url, headers=headers, timeout=timeout)
            else:
                page = _account_get(url, account, akey, timeout)
            if cacheable and page.status == 200 and not page.truncated:
                _disk_put(page)
        page.budget = timeout
        if page.status < 500 and page.status not in (202, 429):
            with _lock:
                _mem[key] = page
                while len(_mem) > 300:
                    _mem.popitem(last=False)
        return page
    finally:
        if owner:
            with _lock:
                _inflight.pop(key, None)
            ev.set()


def _cookie_host(url):
    host = host_of(url)
    return host if "." in host else host + ".local"         # how http.cookiejar names a host without a dot


def _account_get(url, account, akey, timeout):
    """Use the supplied account on its own host only: cookie first, then the site's own login form."""
    with _lock:
        jar = _jars.setdefault(akey, http.cookiejar.CookieJar())
    cookie = str(account.get("cookie") or "").replace("\r", "").replace("\n", "")
    if cookie and not any(c.name in cookie for c in jar):   # into the jar, so it goes along with whatever the site sets later
        for name, _, value in (x.strip().partition("=") for x in cookie.split(";")):
            if name:
                jar.set_cookie(http.cookiejar.Cookie(0, name, value, None, False, _cookie_host(url), False, False, "/", True, False, None, True, None, None, {}))
    page = _request(url, jar=jar, timeout=timeout)
    import signals
    if account.get("password") and (page.status in (401, 403) or signals.looks_locked(page.text, page.final_url)):
        import parse
        if not account.get("login_url") and host_of(page.final_url) == host_of(url) and parse.login_form(page.text):
            account = {**account, "login_url": page.final_url}      # the site itself led to its login form
        if account.get("login_url") and _login(url, account, jar, timeout):
            page = _request(url, jar=jar, timeout=timeout)
    return page


def _login(url, account, jar, timeout):
    import parse
    login_url = clean_url(urllib.parse.urljoin(url, account["login_url"]))
    try:
        lp = _request(login_url, jar=jar, timeout=timeout)
        form = parse.login_form(lp.text)
        user, pw = str(account.get("username") or ""), str(account["password"])
        fields, action = {"username": user, "password": pw}, login_url
        if form:
            fields = dict(form["hidden"])
            fields[form["user"] or "username"] = user
            fields[form["password"]] = pw
            action = clean_url(urllib.parse.urljoin(lp.final_url, form["action"] or lp.final_url))
        if host_of(action) != host_of(url):
            return False
        r = _request(action, data=urllib.parse.urlencode(fields).encode(), jar=jar, timeout=timeout,
                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        return r.status < 400
    except FetchError:
        return False
