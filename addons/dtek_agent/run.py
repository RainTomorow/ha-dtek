import json, re, asyncio, gc, ctypes, os
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
from aiohttp import web
from playwright.async_api import async_playwright

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'

# Only these go into a URL. Anything else would let a caller point the browser at any site
REGIONS = {"kem", "krem", "oem", "dnem"}
METHODS = {"getStreets", "getHomeNum", "checkDisconUpdate"}
MAX_FORMS, MAX_VALUE = 4, 200

# The page may only talk to DTEK and its WAF. A hacked page can't pull exploits from elsewhere
# or reach into the LAN (192.168.x, the HA API...) through the browser.
ALLOWED_HOST = re.compile(r"^(www\.)?dtek-(kem|krem|oem|dnem)\.com\.ua$|(^|\.)incapsula\.com$|(^|\.)imperva\.com$")

# DTEK's own ajax call, run from inside the page so it carries the page's cookies
AJAX_JS = '''async ([url, csrf, data]) => {
    const r = await fetch(url, {
        method: "POST",
        headers: {"X-CSRF-Token": csrf, "X-Requested-With": "XMLHttpRequest",
                  "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8"},
        body: new URLSearchParams(data)
    });
    return await r.json();
}'''

# The WAF's challenge script: the only script a page may run in strict mode
WAF_PATH = "/_Incapsula_Resource"
WAF_SCRIPT = re.compile(r'<script\b[^>]*\bsrc=["\']?' + re.escape(WAF_PATH) + r'[^>]*>\s*</script\s*>', re.I)
# Strict: no page JS but the WAF's. Relaxed (add-on option): the page as DTEK serves it
RELAXED = False
try:
    with open("/data/options.json") as f: RELAXED = bool(json.load(f).get("relaxed_mode"))
except Exception:
    pass
# V8 without JIT and WebAssembly: most browser exploits need one of them
JS_FLAGS = "--js-flags=--jitless --no-expose-wasm"

def defang(html):
    """DTEK's page with every script removed except the WAF's challenge script, and no inline
    handlers, frames or plugins. Nothing the agent needs is in DTEK's JS: the CSRF token is a
    <meta>, the ajax calls are our own."""
    keep = WAF_SCRIPT.findall(html)
    html = re.sub(r'<script\b.*?</script\s*>', '', html, flags=re.I | re.S)
    html = re.sub(r'<script\b[^>]*>', '', html, flags=re.I)
    html = re.sub(r'<\s*/?\s*(iframe|frame|frameset|object|embed|applet|base|portal)\b[^>]*>', '', html, flags=re.I)
    html = re.sub(r'\son[a-z]+\s*=\s*("[^"]*"|\'[^\']*\'|[^\s>]+)', '', html, flags=re.I)
    html = re.sub(r'javascript\s*:', 'blocked:', html, flags=re.I)
    if keep:
        tail = "".join(keep)
        html = re.sub(r'</body\s*>', tail + '</body>', html, count=1, flags=re.I) if re.search(r'</body\s*>', html, re.I) else html + tail
    return html

def csp(host):
    """Belt and braces for whatever defang misses: only the WAF script, nothing inline."""
    return (f"script-src https://{host}{WAF_PATH} 'unsafe-eval'; object-src 'none'; frame-src 'none'; "
            f"worker-src 'none'; base-uri 'none'; form-action 'none'")

class WafTimeout(Exception): pass
class BadRequest(Exception): pass

def force_cleanup():
    gc.collect()
    try:
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except:
        pass

def norm_house(h):
    return str(h).strip().lower().replace(" ", "").replace("/", "").replace("-", "").translate(str.maketrans("abekmohpctx", "абекмонрстх"))

def check_region(region):
    if region not in REGIONS: raise BadRequest("unknown region")
    return region

def check_form(f):
    if not isinstance(f, dict) or f.get("method") not in METHODS or len(f) > 12: raise BadRequest("bad form")
    for k, v in f.items():
        if not isinstance(k, str) or not isinstance(v, str) or len(k) > 40 or len(v) > MAX_VALUE: raise BadRequest("bad form field")
    return f

def make_guard(raw_pages, strict):
    async def guard(route):
        req = route.request
        if req.resource_type in ("image", "media", "font", "stylesheet", "websocket", "eventsource", "manifest", "other"): return await route.abort()
        u = urlsplit(req.url)
        if u.scheme != "https" or not ALLOWED_HOST.search(u.hostname or ""):
            print(f"Blocked request to {u.scheme}://{u.hostname}")
            return await route.abort()
        # DTEK's own script files are never needed, only the WAF's
        if req.resource_type == "script" and u.path != WAF_PATH: return await route.abort()
        if strict and req.resource_type == "document":
            resp = await route.fetch(max_redirects=5)
            ctype = resp.headers.get("content-type", "")
            if "html" not in ctype: return await route.abort()
            html = await resp.text()
            raw_pages.append(html)   # read as text only (the 2.1 /fetch schedule), never run
            headers = {k: v for k, v in resp.headers.items() if k.lower() not in ("content-length", "content-encoding", "content-security-policy", "transfer-encoding")}
            headers["content-security-policy"] = csp(u.hostname)
            return await route.fulfill(status=resp.status, headers=headers, body=defang(html))
        await route.continue_()
    return guard

async def launch(p, args):
    """Chromium's own sandbox when the kernel allows it; without it only if it refuses to start."""
    try:
        return await p.chromium.launch(headless=True, chromium_sandbox=True, args=args)
    except Exception as e:
        print(f"Sandboxed launch failed ({str(e).splitlines()[0][:120]}), starting without the sandbox")
        return await p.chromium.launch(headless=True, chromium_sandbox=False, args=args + ["--no-sandbox"])

@asynccontextmanager
async def dtek_page(region):
    """Strict first; the page as served only with the relaxed_mode option."""
    try:
        async with _dtek_page(region, True) as r:
            yield r
            return
    except WafTimeout:
        if not RELAXED:
            print("WAF not passed in strict mode (relaxed_mode is off)")
            raise
        print("WAF not passed in strict mode, retrying relaxed")
    async with _dtek_page(region, False) as r:
        yield r

@asynccontextmanager
async def _dtek_page(region, strict):
    """A shutdowns page past the WAF, plus its CSRF token. One browser per request, closed after."""
    url = f"https://www.dtek-{check_region(region)}.com.ua/ua/shutdowns"
    raw_pages = []
    async with async_playwright() as p:
        browser = await launch(p, [
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage", # Saves RAM
            "--disable-gpu",           # Saves RAM
            "--disable-infobars",
            "--window-position=0,0",
            "--disable-extensions",
            "--disable-webgl", "--disable-3d-apis", "--disable-webrtc",
            JS_FLAGS,
            f"--user-agent={UA}"
        ])
        try:
            ctx = await browser.new_context(user_agent=UA, viewport={'width': 1920, 'height': 1080}, locale='uk-UA', timezone_id='Europe/Kiev',
                                            accept_downloads=False, service_workers="block", permissions=[])
            await ctx.route("**/*", make_guard(raw_pages, strict))
            await ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
            page = await ctx.new_page()
            page.on("popup", lambda pop: asyncio.ensure_future(pop.close()))
            await page.goto(url, wait_until='domcontentloaded', timeout=90000)
            try:
                await page.wait_for_selector('input[name="street"]', timeout=15000)
                print("Page loaded successfully (Search form found).")
            except:
                print("Search form missing. Waiting for WAF/Captcha to clear...")
                try:
                    await page.wait_for_selector('meta[name="csrf-token"]', timeout=30000)
                except:
                    print("WAF Timeout")
                    raise WafTimeout()

            csrf = None
            csrf_el = await page.query_selector('meta[name="csrf-token"]')
            if csrf_el:
                csrf = await csrf_el.get_attribute('content')
            if not csrf:
                content = raw_pages[-1] if raw_pages else await page.content()
                match = re.search(r'"csrf-token":\s*"([^"]+)"', content) or re.search(r'csrfToken\s*=\s*[\'"]([^\'"]+)[\'"]', content)
                if match: csrf = match.group(1)
            if not csrf or len(csrf) > 200:
                raise RuntimeError("No CSRF Token")
            raw = raw_pages[-1] if raw_pages else await page.content()
            yield page, csrf, f"https://www.dtek-{region}.com.ua/ua/ajax", raw
        finally:
            await browser.close()

async def ajax(request):
    """{"region": "kem", "forms": [{"method": "getStreets"}, ...]} -> {"answers": [...]}
    Same requests the integration makes itself, for when DTEK's WAF won't let it."""
    try:
        data = await request.json()
        region, forms = check_region(data.get("region")), data.get("forms") or []
        if not isinstance(forms, list) or not 0 < len(forms) <= MAX_FORMS: raise BadRequest("bad forms")
        forms = [check_form(f) for f in forms]
        print(f"Ajax: {region} | {', '.join(f['method'] for f in forms)}")
        async with dtek_page(region) as (page, csrf, url, _):
            answers = [await page.evaluate(AJAX_JS, [url, csrf, f]) for f in forms]
        return web.json_response({"answers": answers})
    except BadRequest as e:
        return web.json_response({"error": str(e)}, status=400)
    except WafTimeout:
        return web.json_response({"error": "WAF Timeout"}, status=503)
    except Exception as e:
        print(f"Server Error: {e}")
        return web.json_response({"error": "agent error"}, status=500)
    finally:
        force_cleanup()

async def fetch_dtek(request):
    """Integration 2.1 API: page schedule + house info."""
    try:
        data = await request.json()
        region = check_region(data.get("region", "kem"))
        city, street, house = (str(data.get(k) or "")[:MAX_VALUE] for k in ("city", "street", "house"))

        print(f"Fetching: {region} | {street} {house}")

        async with dtek_page(region) as (page, csrf, url, raw):
            raw_sched = {}
            try:
                match = re.search(r'DisconSchedule\.fact\s*=\s*({.*?})\s*(?:;|</script>)', raw, re.DOTALL)
                if match: raw_sched = json.loads(match.group(1))
            except: pass

            house_info = {}
            if street and house:
                fields = [("street", street), ("house", house)]
                if region != "kem" and city: fields.insert(0, ("city", city))
                form = {"method": "getHomeNum"}
                for i, (k, v) in enumerate(fields):
                    form[f"data[{i}][name]"], form[f"data[{i}][value]"] = k, v

                resp = await page.evaluate(AJAX_JS, [url, csrf, form])
                d_block = resp.get('data', {}) if isinstance(resp, dict) else {}
                house_info = d_block.get(house)
                if not house_info:
                    for k, v in d_block.items():
                        if norm_house(k) == norm_house(house):
                            house_info = v
                            break
                if not house_info: house_info = {}

        return web.json_response({"raw_schedule": raw_sched, "house_info": house_info})

    except BadRequest as e:
        return web.json_response({"error": str(e)}, status=400)
    except WafTimeout:
        return web.json_response({"error": "WAF Timeout"}, status=503)
    except Exception as e:
        print(f"Server Error: {e}")
        return web.json_response({"error": "agent error"}, status=500)

    finally:
        force_cleanup()
        print("RAM Cleanup executed.")

app = web.Application(client_max_size=64 * 1024)
app.router.add_post('/fetch', fetch_dtek)
app.router.add_post('/ajax', ajax)

if __name__ == '__main__':
    print("DTEK Agent listening on port 8080...")
    web.run_app(app, port=8080)
