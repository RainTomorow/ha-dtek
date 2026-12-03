"""The agent's filters, without Playwright or a browser."""
import importlib.util
import pathlib
import sys
import types
import unittest

pw = types.ModuleType("playwright"); pwa = types.ModuleType("playwright.async_api"); pwa.async_playwright = None
sys.modules.setdefault("playwright", pw); sys.modules.setdefault("playwright.async_api", pwa)
try: import aiohttp.web  # noqa: F401
except ImportError:   # only the app object is built at import time
    ah = types.ModuleType("aiohttp"); ah.web = types.SimpleNamespace(
        Application=lambda **k: types.SimpleNamespace(router=types.SimpleNamespace(add_post=lambda *a: None)),
        json_response=None, run_app=None)
    sys.modules["aiohttp"] = ah
_p = pathlib.Path(__file__).parents[1] / "addons" / "dtek_agent" / "run.py"
_spec = importlib.util.spec_from_file_location("agent_run", _p)
R = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(R)

EVIL = '''<html><head><script>steal()</script><SCRIPT type="module" src="https://evil.com/x.js"></SCRIPT>
<script src="/_Incapsula_Resource?SWJIYLWA=abc"></script><base href="https://evil.com/"><meta name="csrf-token" content="TOK">
<script
>multi
line()</script ><script src=/assets/jquery.js>
</head><body onload="pwn()"><img src=x onerror=alert(1)><a href="JavaScript:alert(1)">x</a><a href = 'javascript :x'>y</a>
<iframe src="https://evil.com"></iframe><object data=x></object><embed src=y><div ONCLICK = 'a()'>z</div>
<form id="discon_form"><input name="street"></form></body></html>'''


class Defang(unittest.TestCase):
    def test_only_waf_script_left(self):
        d = R.defang(EVIL).lower()
        self.assertEqual(d.count("<script"), 1)
        self.assertIn('src="/_incapsula_resource?swjiylwa=abc"', d)
        for bad in ("steal", "evil.com/x.js", "multi", "jquery", "onload", "onerror", "onclick", "javascript", "<iframe", "<object", "<embed", "<base"):
            self.assertNotIn(bad, d)

    def test_keeps_what_the_agent_needs(self):
        d = R.defang(EVIL)
        self.assertIn('<meta name="csrf-token" content="TOK">', d)
        self.assertIn('<input name="street">', d)

    def test_csp(self):
        c = R.csp("www.dtek-kem.com.ua")
        self.assertIn("script-src https://www.dtek-kem.com.ua/_Incapsula_Resource 'unsafe-eval';", c)
        self.assertNotIn("unsafe-inline", c)
        for d in ("object-src 'none'", "frame-src 'none'", "base-uri 'none'", "worker-src 'none'"): self.assertIn(d, c)


class Inputs(unittest.TestCase):
    def test_hosts(self):
        ok = lambda h: bool(R.ALLOWED_HOST.search(h))
        for h in ("www.dtek-kem.com.ua", "dtek-oem.com.ua", "x.incapsula.com"): self.assertTrue(ok(h), h)
        for h in ("dtek-kem.com.ua.evil.com", "evilincapsula.com", "192.168.1.10", "homeassistant.local", "www.dtek-xyz.com.ua", ""):
            self.assertFalse(ok(h), h)

    def test_region(self):
        self.assertEqual(R.check_region("krem"), "krem")
        for r in ("kem.com.ua@evil.com/#", "", None, "KEM"):
            with self.assertRaises(R.BadRequest): R.check_region(r)

    def test_forms(self):
        R.check_form({"method": "getHomeNum", "data[0][name]": "street", "data[0][value]": "вул. Армійська"})
        for f in ({"method": "eval"}, {"method": "getStreets", "x": "y" * 300}, {"method": "getStreets", "a": 1}, "x", {}):
            with self.assertRaises(R.BadRequest): R.check_form(f)

    def test_flags(self):
        self.assertIn("--jitless", R.JS_FLAGS)
        self.assertFalse(R.RELAXED)   # no /data/options.json here: strict


if __name__ == "__main__":
    unittest.main()
