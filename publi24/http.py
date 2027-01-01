"""Paced GETs to the public site: anonymous, or with the saved session when there is one."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import fcntl
import hashlib
from http.client import HTTPException, IncompleteRead
import json
import os
from pathlib import Path
import random
import re
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from importlib.metadata import version

from cli_session import require_installed
from cli_session import Busy
from cli_session.pacing import Count, seconds_to_room

ORIGIN = "https://www.publi24.ro"
ROBOTS = ORIGIN + "/robots.txt"
VERSION = version("publi24-cli")
AGENT = "publi24-cli"
SETTINGS = ("PUBLI24_MAX_AGE", "PUBLI24_MIN_INTERVAL", "PUBLI24_CHROME_PROFILE", "PUBLI24_USER_AGENT")
SEARCH_PATH = r"/anunturi/imobiliare/(?:de-vanzare|de-inchiriat)/(?:apartamente|case|terenuri)/"
DETAIL_PATH = SEARCH_PATH + r"(?:[a-z0-9-]+/)*anunt/[a-z0-9-]+/[a-z0-9]{32}\.html"
SEARCH_QUERY = {"orderby", "ordered", "pag", "minprice", "maxprice", "storey", "commercial", "currency"}
BUNDLE_PATH = r"/bundles/(?:searchfilters_js|searchjsnorefresh|detailadjs)"


class Failure(Exception):
    def __init__(self, exit_code, message, kind=None, retryable=False):
        super().__init__(message)
        self.exit_code = exit_code
        self.kind = kind or {1: "local_error", 2: "usage", 3: "auth", 4: "upstream", 5: "blocked", 6: "upstream"}[exit_code]
        self.retryable = retryable
        self.write_happened = False
        self.next_step = None


def xdg(name, fallback):
    return Path(os.environ.get(name) or Path.home() / fallback) / "publi24"


def config():
    path = xdg("XDG_CONFIG_HOME", ".config") / "config"
    values = {}
    if path.exists():
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in SETTINGS:
                values[key.strip()] = value.strip().strip("\"'")
    return path, {**values, **{key: os.environ[key] for key in SETTINGS if key in os.environ}}

PATIENCE = 150  # a caller gives a command 180 s: a wait for room in the count ends before that, as «busy»


def busy(until):
    return Failure(5, f"busy: the request count of Publi24 is at its limit; nothing was sent. Try again after {stamp(until)}", "busy", retryable=True)


def wait_for_room():
    """Waits, with no lock held, until the shared count has room for a request; adds nothing. Raises busy when that is over PATIENCE away."""
    count, deadline = Count("publi24"), time.time() + PATIENCE
    while True:
        caps, weights = count.figures()
        now = time.time()
        spent = [row for row in count.spent() if row[0] <= now]
        delay = max((seconds_to_room(spent, now, window, cap, weights.get("request", 1)) for window, cap in caps.items()), default=0)
        if not delay:
            return
        if now + delay > deadline:
            raise busy(now + delay)
        time.sleep(min(delay, 60))


def count_request():
    """Adds one request to the shared count. Room was waited for before the lock."""
    try:
        Count("publi24").take(deadline=time.time() + 5)
    except Busy as exc:
        raise busy(exc.until) from None


def stamp(timestamp=None):
    return datetime.fromtimestamp(time.time() if timestamp is None else timestamp, timezone.utc).isoformat()


def checked(url, kind=None):
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise Failure(2, "Invalid URL") from exc
    if (parts.scheme, parts.netloc) != ("https", "www.publi24.ro") or parts.fragment:
        raise Failure(2, "Use an HTTPS URL on www.publi24.ro")
    keys = {k for k, _ in parse_qsl(parts.query, keep_blank_values=True)}
    route = None
    if re.fullmatch(DETAIL_PATH, parts.path) and not parts.query:
        route = "detail"
    elif re.fullmatch(SEARCH_PATH + r"(?:[a-z0-9-]+/){0,2}", parts.path) and keys <= SEARCH_QUERY:
        route = "search"
    elif re.fullmatch(BUNDLE_PATH, parts.path) and keys <= {"v", "av"}:
        route = "bundle"
    elif url == ROBOTS:
        route = "robots"
    if route is None or (kind is not None and route != kind):
        raise Failure(2, "URL is outside the supported public read routes")
    return parts


class Robots:
    """Match the product token, wildcard and longest path rules in robots.txt."""
    def __init__(self, body):
        groups = []
        agents, rules, delay = [], [], 0
        has_directives = False
        for line in body.splitlines():
            key, _, value = line.split("#", 1)[0].partition(":")
            key, value = key.strip().lower(), value.strip()
            if key == "user-agent":
                if has_directives:
                    groups.append((agents, rules, delay))
                    agents, rules, delay, has_directives = [], [], 0, False
                agents.append(value.lower())
            elif agents and key in {"allow", "disallow", "crawl-delay"}:
                has_directives = True
                if key == "crawl-delay" and re.fullmatch(r"\d+(?:\.\d+)?", value):
                    delay = max(delay, float(value))
                elif key != "crawl-delay" and value.startswith("/"):
                    rules.append((value, key == "allow"))
        groups.append((agents, rules, delay))
        selected = [g for g in groups if AGENT in g[0]] or [g for g in groups if "*" in g[0]]
        self.rules = [rule for _, rules, _ in selected for rule in rules]
        self.delay = max((g[2] for g in selected), default=0)

    def allows(self, url):
        parts = urlsplit(url)
        target = parts.path + ("?" + parts.query if parts.query else "")
        matches = [(0, True)]
        for rule, allow in self.rules:
            pattern = re.escape(rule.removesuffix("$")).replace(r"\*", ".*")
            if re.match(pattern + ("$" if rule.endswith("$") else ""), target):
                matches.append((len(rule.encode()), allow))
        return max(matches)[1]

    def summary(self):
        return {"status": "available", "source_url": ROBOTS,
                "rules": [{"path": path, "allowed": allowed} for path, allowed in self.rules],
                "crawl_delay_seconds": self.delay}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def atomic_json(path, data):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_json(path):
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    if not isinstance(value, dict):
        raise ValueError("state file is not a JSON object")
    return value


def retry_until(headers, default):
    value = (headers.get("retry-after") or "").strip()
    if value.isdigit():
        return time.time() + max(1, int(value))
    if value:
        try:
            return max(time.time() + 1, parsedate_to_datetime(value).timestamp())
        except (ValueError, TypeError, OverflowError):
            pass
    return time.time() + default


def get(url):
    """One anonymous GET, no redirects. The saved-session reads go through cli-session, which has the same installed-copy check."""
    require_installed()
    opener = build_opener(ProxyHandler({}), NoRedirect())
    request = Request(url, method="GET", headers={"User-Agent": f"{AGENT}/{VERSION}"})
    try:
        response = opener.open(request, timeout=30)
    except HTTPError as exc:
        response = exc
    with closing(response):
        try:
            return response.code, response.headers, response.read(10_000_001)
        except IncompleteRead as exc:
            if response.code not in (403, 429):
                raise
            return response.code, response.headers, exc.partial  # a block whose page is cut is still a block


def met(reason, method, url):
    """The stop with the request that met it: every later command of the cooldown says it, whoever ran the first one."""
    return f"{reason} at {method} {urlsplit(url).path}"


def is_challenge(headers, raw):
    """The site's challenge page (header or page marker); the same test for public reads and own-account calls."""
    sample = raw[:24000].lower()
    return (headers.get("cf-mitigated", "").lower() == "challenge" or
            any(marker in sample for marker in (b"<title>just a moment", b"<title>attention required", b"window._cf_chl_opt",
                                                b"captcha-delivery.com/captcha", b"<title>access denied", b"<title>captcha")))


class Client:
    def __init__(self, max_age, fresh=False, min_interval=0):
        self.cache = xdg("XDG_CACHE_HOME", ".cache")
        self.state = xdg("XDG_STATE_HOME", ".local/state")
        self.clock = self.state / "clock.json"
        self.max_age, self.fresh = max_age, fresh
        self.min_interval = min_interval
        self.requests = self.cache_hits = 0
        self.policy = None
        self.wrote = None  # (what, where to read it back) once a write left; whatever fails after that is unconfirmed

    def cached(self, url):
        key = hashlib.sha256(url.encode()).hexdigest()
        return self.cache / (key + ".json")

    def forget(self):
        """A write changed the site: no cached public page may answer the read-back. The robots policy stays."""
        for entry in self.cache.glob("*.json"):
            if entry != self.cached(ROBOTS):
                entry.unlink(missing_ok=True)

    def robots_status(self):
        cached = read_json(self.cached(ROBOTS))
        if cached is None:
            return {"status": "uncached", "source_url": ROBOTS}
        return {**Robots(cached["body"]).summary(), "retrieved_utc": cached["retrieved_utc"],
                "stale": not self.max_age or time.time() - cached["time"] > 86400}  # as fetch() judges it

    @contextmanager
    def gate(self):
        """One request at a time across processes; refuses while a cooldown or backoff is running."""
        self.cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (self.state / "http.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            clock = read_json(self.clock) or {}
            if clock.get("until", 0) > time.time():
                if clock.get("reason", "").startswith("HTTP 5"):
                    raise Failure(4, "Site backoff until " + stamp(clock["until"]), retryable=True)
                raise Failure(5, f"Site cooldown until {stamp(clock['until'])} ({clock.get('reason') or 'blocked'})")
            yield clock

    def exchange(self, clock, url):
        """Pace, send and classify one GET (inside gate()). Challenges and 403/429 start the cooldown. With a saved session
        (auth-import) it goes through cli-session with the user's Chrome cookies and headers."""
        from . import account  # imported here: account imports this module
        if account.read_jar(account.files()[0]):
            reply = account.send_saved(self, "GET", url)  # cli-session paces on this clock file and halts on its own stops
            return reply.status, reply.headers, reply.body, reply.body[:24000].lower()
        delay = max(self.min_interval, random.uniform(1, 2), self.policy.delay if self.policy else 0)
        elapsed = time.time() - clock.get("last", 0)  # wall clock, like cli-session's pacer, which shares this file
        if 0 <= elapsed < delay:
            time.sleep(delay - elapsed)
        atomic_json(self.clock, {"last": time.time()})
        try:
            count_request()
            self.requests += 1
            status, headers, raw = get(url)
        except (OSError, HTTPException) as exc:  # a body cut half-way is an HTTPException
            raise Failure(4, "Publi24 connection failed", retryable=True) from exc
        finally:
            clock = {"last": time.time()}
            atomic_json(self.clock, clock)
        sample = raw[:24000].lower()
        challenge = is_challenge(headers, raw)
        if status in (403, 429) or challenge:
            clock["until"] = max(time.time() + 60, retry_until(headers, 3600 if status == 429 else 21600))
            clock["reason"] = met("challenge" if challenge else f"HTTP {status}", "GET", url)
            atomic_json(self.clock, clock)
            raise Failure(5, f"{clock['reason']}. Site cooldown until {stamp(clock['until'])}")
        if status == 401:
            raise Failure(3, "Publi24 requires authentication for this resource")
        if 500 <= status < 600:
            clock["until"] = retry_until(headers, 60)
            clock["reason"] = f"HTTP {status}"
            atomic_json(self.clock, clock)
            raise Failure(4, f"HTTP {status}. Site backoff until " + stamp(clock["until"]), retryable=True)
        return status, headers, raw, sample

    def stored(self, url, entry, force):
        """The cached answer of `url` while it may still be used, else None."""
        if force or self.fresh or self.max_age <= 0:
            return None
        cached = read_json(entry)
        return cached if cached and time.time() - cached["time"] <= (86400 if url == ROBOTS else self.max_age) else None

    def fetch(self, url, *, force=False):
        checked(url)
        if url != ROBOTS:
            if self.policy is None:
                self.policy = Robots(self.fetch(ROBOTS)["body"])
            if not self.policy.allows(url):
                raise Failure(5, "robots.txt disallows this route", "robots_denied")
        entry = self.cached(url)
        if not self.stored(url, entry, force):
            wait_for_room()
        with self.gate() as clock:
            if cached := self.stored(url, entry, force):
                self.cache_hits += 1
                return cached
            status, headers, raw, sample = self.exchange(clock, url)
            if status not in (200, 404, 410) or len(raw) > 10_000_000:
                raise Failure(4, f"Unexpected Publi24 response (HTTP {status})",
                              retryable=status >= 500)
            if url == ROBOTS and status == 200 and (b"<html" in sample or b"<!doctype" in sample):
                raise Failure(4, "robots.txt did not return a policy")
            now = time.time()
            result = {"source_url": url, "retrieved_utc": stamp(now), "time": now,
                      "status": status, "body": raw.decode("utf-8-sig", errors="replace") if status == 200 else ""}
            atomic_json(entry, result)
            return result

    def account(self, url, run):
        """Own-account request: robots-checked like every route; `run()` sends it inside the gate, so the lock, the clock file and the cooldown are the public reads'."""
        if self.policy is None:
            self.policy = Robots(self.fetch(ROBOTS)["body"])
        if not self.policy.allows(url):
            raise Failure(5, "robots.txt disallows this route", "robots_denied")
        wait_for_room()
        with self.gate():
            return run()
