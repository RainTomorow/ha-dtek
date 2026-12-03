"""Talking to DTEK. Every call goes the cheapest way first:

1. straight to the site's /ua/ajax with a plain HTTP client (no browser, a few KB);
2. the Playwright agent add-on, which runs the same requests from inside a real page;
3. the old cloudscraper / curl_cffi scraping;
plus the GitHub mirror for queue schedules when DTEK can't be reached at all.
"""
import asyncio
import json
import logging
import re
import time
import urllib.parse

import aiohttp
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession

from .const import AGENT_HOSTS, MIRROR_URL, REGIONS
from .schedule import (
    clean_fact, clean_house, clean_houses, clean_preset, clean_streets, csrf_from_cookie, find_house, mask_csrf,
)

_LOGGER = logging.getLogger(__name__)

UA = "HomeAssistant dtek_shutdowns/2.2.0 (+https://github.com/RainTomorow/ha-dtek)"
OLD_FACT = "01.01.2000 00:00"   # any stamp older than DTEK's makes it send the whole schedule
DIRECT_PAUSE = 3600             # after the WAF blocks plain requests, don't knock again for an hour
REQUEST_GAP = 2.0               # s between plain requests
MAX_BODY = 4 * 1024 * 1024      # biggest answer we read (Kyiv region streets are ~0.5 MB)


class DtekError(Exception): pass
class Blocked(DtekError): pass


async def read_text(r):
    """The body, refusing anything absurdly big instead of reading it all into RAM."""
    if (r.content_length or 0) > MAX_BODY: raise DtekError("answer too big")
    body = bytearray()
    async for chunk in r.content.iter_chunked(65536):
        body += chunk
        if len(body) > MAX_BODY: raise DtekError("answer too big")
    return body.decode(r.charset or "utf-8", errors="replace")


def read_json(text):
    try: d = json.loads(text)
    except ValueError as e: raise DtekError("not JSON") from e
    if not isinstance(d, dict): raise DtekError("not a JSON object")
    return d


def form(method, fields=(), **extra):
    """jQuery's $.post encoding of serializeArray(): data[0][name]=city&data[0][value]=..."""
    f = {"method": method, **extra}
    for i, (k, v) in enumerate((k, v) for k, v in fields if v):
        f[f"data[{i}][name]"], f[f"data[{i}][value]"] = k, v
    return f


def address_fields(code, city, street, house=None):
    has_city = next((r[2] for r in REGIONS.values() if r[0] == code), True)
    return [("city", city if has_city else None), ("street", street), ("house", house)]


class DtekApi:
    def __init__(self, hass, region, agent_url=None):
        self.hass = hass
        self.code, self.mirror_file, self.has_city = REGIONS.get(region, REGIONS["Kyiv City"])
        self.base = f"https://www.dtek-{self.code}.com.ua"
        # agent 1.3 has no published port; HA reaches it by add-on hostname. The configured
        # URL (localhost:8080 from 2.1) goes first, the first one that answers is kept.
        url = (agent_url or "").rstrip("/")
        self.agent_urls = list(dict.fromkeys([url, *AGENT_HOSTS])) if url else []
        self._session = None
        self._direct_paused_until = 0
        self._last_request = 0
        self._mirror_etag, self._mirror = None, None
        self.last_source = None

    # --- plain HTTP ---
    def _http(self):
        if self._session is None:
            self._session = async_create_clientsession(self.hass, cookie_jar=aiohttp.CookieJar())
        return self._session

    async def close(self):
        if self._session is not None: await self._session.close(); self._session = None

    def _csrf(self):
        for c in self._http().cookie_jar:
            if c.key.startswith("_csrf"): return csrf_from_cookie(urllib.parse.unquote(c.value))
        return None

    async def _direct(self, f):
        if time.time() < self._direct_paused_until: raise Blocked("paused after WAF block")
        h = {"User-Agent": UA, "Accept": "application/json", "X-Requested-With": "XMLHttpRequest",
             "Origin": self.base, "Referer": f"{self.base}/ua/shutdowns"}
        for _ in range(2):
            tok = self._csrf()
            if tok: h["X-CSRF-Token"] = mask_csrf(tok)
            # the WAF challenges quick bursts: keep requests of one session apart
            wait = self._last_request + REQUEST_GAP - time.monotonic()
            if wait > 0: await asyncio.sleep(wait)
            self._last_request = time.monotonic()
            async with self._http().post(f"{self.base}/ua/ajax", data=f, headers=h, timeout=aiohttp.ClientTimeout(total=30)) as r:
                text = await read_text(r)
            if "_Incapsula_Resource" in text:
                self._direct_paused_until = time.time() + DIRECT_PAUSE
                raise Blocked("WAF challenge")
            # the first POST of a session is a 400 that sets the _csrf cookie
            if r.status == 400 and not tok: continue
            if r.status != 200: raise DtekError(f"HTTP {r.status}")
            return read_json(text)
        raise DtekError("no CSRF cookie")

    # --- agent add-on ---
    async def _agent_post(self, path, payload, timeout):
        """POST to the first agent URL that accepts a connection."""
        if not self.agent_urls: raise DtekError("no agent")
        s, err = async_get_clientsession(self.hass), None
        for url in self.agent_urls:
            try:
                async with s.post(f"{url}{path}", json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                    status, text = r.status, await read_text(r)
            except aiohttp.ClientConnectorError as e:   # not there; try the next address
                err = e; continue
            self.agent_urls.remove(url); self.agent_urls.insert(0, url)
            if status == 404: raise NotImplementedError
            if status != 200: raise DtekError(f"agent HTTP {status}")
            return read_json(text)
        raise DtekError(f"agent not reachable: {err}")

    async def _agent(self, forms):
        """One browser launch for several requests. 404 means an agent older than 1.2.0."""
        answers = (await self._agent_post("/ajax", {"region": self.code, "forms": forms}, 150)).get("answers")
        if not isinstance(answers, list) or len(answers) != len(forms) or not all(isinstance(a, dict) for a in answers):
            raise DtekError("agent answer malformed")
        return answers

    async def _agent_fetch(self, city, street, house):
        """Agent 1.1.0 API: page schedule + house info."""
        d = await self._agent_post("/fetch", {"region": self.code, "city": city, "street": street, "house": house}, 120)
        return clean_fact(d.get("raw_schedule")), clean_house(d.get("house_info")) if d.get("house_info") else {}

    async def ajax(self, forms):
        """Answers for several ajax forms, direct first, then through the agent."""
        try:
            out = [await self._direct(f) for f in forms]
            self.last_source = "DTEK"
            return out
        except (DtekError, aiohttp.ClientError, asyncio.TimeoutError) as e:
            _LOGGER.debug("%s direct: %s", self.code, e)
            err = e
        try:
            out = await self._agent(forms)
            self.last_source = "Agent"
            return out
        except NotImplementedError: raise
        except (DtekError, aiohttp.ClientError, asyncio.TimeoutError, KeyError) as e:
            _LOGGER.debug("%s agent: %s", self.code, e)
            raise DtekError(f"direct: {err}; agent: {e}") from e

    # --- what the integration asks for ---
    async def streets(self):
        """{city: [streets]} for regions with cities, {"": [streets]} for Kyiv."""
        a = (await self.ajax([form("getStreets")]))[0]
        st = clean_streets(a.get("streets"))
        if isinstance(st, list): return {"": st}
        if st and all(isinstance(v, list) for v in st.values()): return st if self.has_city else {"": sorted({s for v in st.values() for s in v})}
        return {"": sorted(st)}

    async def houses(self, city, street):
        """({house: info}, fact)"""
        a = (await self.ajax([form("getHomeNum", address_fields(self.code, city, street) + [("updateFact", OLD_FACT)])]))[0]
        return clean_houses(a.get("data")), clean_fact(a.get("fact"))

    async def fetch(self, city=None, street=None, house=None):
        """(fact, preset, house_info or None) using whichever way works."""
        # one request either way: getHomeNum with a stale updateFact brings the schedule along
        if street: f = form("getHomeNum", address_fields(self.code, city, street, house) + [("updateFact", OLD_FACT)])
        else: f = form("checkDisconUpdate", update=OLD_FACT)
        try:
            a = (await self.ajax([f]))[0]
            info = clean_house(find_house(clean_houses(a.get("data")), house)) if street else None
            return clean_fact(a.get("fact")), clean_preset(a.get("preset")), info
        except NotImplementedError:
            raw, info = await self._agent_fetch(city, street, house)
            self.last_source = "Agent"
            return raw, {}, info if street else None
        except DtekError as e:
            _LOGGER.debug("%s: %s, trying the old scrapers", self.code, e)
        raw, info = await self.hass.async_add_executor_job(_legacy_fetch, self.code, city, street, house)
        self.last_source = "Scraper"
        return clean_fact(raw), {}, clean_house(info) if street else None

    async def mirror(self):
        """(fact, preset) from the GitHub copy; ETag keeps repeat downloads at a 304."""
        h = {"If-None-Match": self._mirror_etag} if self._mirror_etag else {}
        s = async_get_clientsession(self.hass)
        async with s.get(MIRROR_URL.format(self.mirror_file), headers=h, timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status == 304 and self._mirror: return self._mirror
            if r.status != 200: raise DtekError(f"mirror HTTP {r.status}")
            d = read_json(await read_text(r))
            self._mirror_etag = r.headers.get("ETag")
        self._mirror = (clean_fact(d.get("fact")), clean_preset(d.get("preset")))
        return self._mirror


# --- the original scrapers, kept as the last resort (blocking, runs in the executor) ---
BASE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "uk,en-US;q=0.9,en;q=0.8",
}


def _legacy_fetch(code, city, street, house):
    import cloudscraper
    from curl_cffi import requests as curl

    def scraper():
        return cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows", "desktop": True})

    sessions = [scraper] if code == "kem" else [scraper, lambda: curl.Session(impersonate="safari15_5"), scraper]
    last = None
    for attempt in range(3):
        for make in sessions:
            try: return _legacy_once(make(), code, city, street, house)
            except Exception as e: last = e; time.sleep(2)
        if attempt < 2: time.sleep(5)
    raise DtekError(f"scrapers failed: {last}")


def _legacy_once(session, code, city, street, house):
    base_url = f"https://www.dtek-{code}.com.ua/ua/shutdowns"
    r = session.get(base_url, headers=BASE_HEADERS, timeout=30)
    if r.status_code != 200: raise DtekError(f"Status {r.status_code}")
    m = re.search(r'<meta[^>]*name=["\']csrf-token["\'][^>]*content=["\']([^"\']+)["\']', r.text)
    sched = re.search(r'DisconSchedule\.fact\s*=\s*({.*?})\s*(?:;|</script>)', r.text, re.DOTALL)
    if not sched: raise DtekError("no schedule on the page")
    raw = json.loads(sched.group(1))
    info = {}
    if street and house and m:
        headers = {**BASE_HEADERS, "X-CSRF-Token": m.group(1), "X-Requested-With": "XMLHttpRequest",
                   "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8", "Referer": base_url}
        time.sleep(1)
        a = session.post(f"https://www.dtek-{code}.com.ua/ua/ajax", data=form("getHomeNum", address_fields(code, city, street, house)), headers=headers, timeout=30)
        if a.status_code == 200: info = find_house(a.json().get("data") or {}, house) or {}
    return raw, info
