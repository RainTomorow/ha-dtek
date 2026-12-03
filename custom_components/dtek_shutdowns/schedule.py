"""Schedule maths. No Home Assistant imports here so tests can run without it."""
import base64
import os
import random
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")

# DTEK hour cell -> (first half off, second half off). "maybe" counts as off, same as before
HALVES = {
    "no": (1, 1), "maybe": (1, 1),
    "first": (1, 0), "mfirst": (1, 0),
    "second": (0, 1), "msecond": (0, 1),
}

MODE_MAIN, MODE_ANY, MODE_ALL = "main", "any", "all"


def norm_house(h):
    return str(h).strip().lower().replace(" ", "").replace("/", "").replace("-", "").translate(str.maketrans("abekmohpctx", "абекмонрстх"))


def norm_group(g):
    return str(g or "").replace("GPV", "").strip()


def find_house(houses, house):
    """DTEK keys houses by its own spelling: "12А", "12/1", "12 корп. 2"."""
    if not houses or not house: return None
    if house in houses: return houses[house]
    for k, v in houses.items():
        if norm_house(k) == norm_house(house): return v
    return None


def house_groups(info):
    return [norm_group(g) for g in (info or {}).get("sub_type_reason") or [] if norm_group(g)]


def parse_dtek_time(s):
    """ "14:30 03.12.2026" or "03.12.2026 14:30" -> aware datetime."""
    s = str(s or "").strip()
    for fmt in ("%H:%M %d.%m.%Y", "%d.%m.%Y %H:%M"):
        try: return datetime.strptime(s, fmt).replace(tzinfo=KYIV_TZ)
        except ValueError: pass
    return None


def fact_time(fact):
    return parse_dtek_time((fact or {}).get("update"))


def newer_fact(a, b):
    """The fact with the later "update" stamp; a wins ties and unreadable stamps."""
    if not b or not b.get("data"): return a
    if not a or not a.get("data"): return b
    ta, tb = fact_time(a), fact_time(b)
    return b if ta and tb and tb > ta else a


def _day_key(day, group):
    if group in day: return group
    for k in (f"GPV{group}", norm_group(group)):
        if k in day: return k
    return None


def group_names(fact, preset=None):
    names = set()
    for day in ((fact or {}).get("data") or {}).values(): names.update(norm_group(k) for k in day)
    names.update(norm_group(k) for k in ((preset or {}).get("sch_names") or {}))
    return sorted(names, key=lambda g: [int(x) if x.isdigit() else 0 for x in g.split(".")])


def build_slots(fact, groups, mode=MODE_MAIN):
    """48 half-hour slots per published day; value 1 = no power. Several groups are
    combined per mode: main = first group only, any = off when any group is off,
    all = off only when every group is off."""
    groups = [g for g in groups if g]
    if mode == MODE_MAIN: groups = groups[:1]
    data = (fact or {}).get("data") or {}
    slots = []
    for ts in sorted(data, key=int):
        day = data[ts] or {}
        keys = [k for k in (_day_key(day, g) for g in groups) if k]
        if not keys: continue
        base = datetime.fromtimestamp(int(ts), KYIV_TZ)
        for h in range(24):
            halves = [HALVES.get((day[k] or {}).get(str(h + 1), "yes"), (0, 0)) for k in keys]
            for half in (0, 1):
                bits = [x[half] for x in halves]
                v = min(bits) if mode == MODE_ALL else max(bits)
                slots.append({"start": base.replace(hour=h, minute=30 * half).isoformat(), "value": v})
    return slots


def slot_now(slots, now):
    cur = None
    for s in slots:
        if datetime.fromisoformat(s["start"]) > now: break
        cur = s
    if cur and now - datetime.fromisoformat(cur["start"]) < timedelta(minutes=30): return cur["value"]
    return None


def transitions(slots, now, limit=4):
    """Upcoming outage starts and power returns after now."""
    out, conn, prev = [], [], None
    for s in slots:
        t = datetime.fromisoformat(s["start"])
        if t <= now: prev = s["value"]; continue
        if prev is not None and s["value"] != prev: (out if s["value"] else conn).append(s["start"])
        prev = s["value"]
        if len(out) >= limit and len(conn) >= limit: break
    return out[:limit], conn[:limit]


def outage_blocks(slots):
    """Merge off slots into (start, end) pairs for the calendar."""
    blocks, start, last = [], None, None
    for s in slots:
        t = datetime.fromisoformat(s["start"])
        if start is not None and last is not None and t != last + timedelta(minutes=30):
            blocks.append((start, last + timedelta(minutes=30))); start = None
        if s["value"] and start is None: start = t
        elif not s["value"] and start is not None: blocks.append((start, t)); start = None
        last = t
    if start is not None: blocks.append((start, last + timedelta(minutes=30)))
    return blocks


def csrf_from_cookie(raw):
    """Yii2 keeps the token PHP-serialized in the _csrf cookie: ...a:2:{i:0;s:..;i:1;s:32:"TOKEN";}"""
    m = re.search(r'i:1;s:\d+:"([^"]+)"', raw or "")
    return m.group(1) if m else None


def mask_csrf(token):
    """What yii.js sends as X-CSRF-Token: base64(mask + mask^token)."""
    t = token.encode()
    mask = os.urandom(len(t))
    return base64.b64encode(mask + bytes(a ^ b for a, b in zip(mask, t))).decode().replace("+", "-").replace("/", "_")


# --- everything from DTEK, the agent or the mirror passes these before it reaches HA ---
GROUP_RE = re.compile(r"^(GPV)?\d{1,4}\.\d{1,2}$")
CELLS = {"yes", *HALVES}


def _s(v, n): return v[:n] if isinstance(v, str) else None


def clean_group(g):
    return g if isinstance(g, str) and GROUP_RE.match(g) else None


def clean_fact(fact, max_days=7, max_groups=300):
    """{"data": {ts: {group: {"1".."24": cell}}}, "update": str, "today": int}, nothing else."""
    if not isinstance(fact, dict) or not isinstance(fact.get("data"), dict): return {}
    data = {}
    for ts, day in list(fact["data"].items())[:max_days]:
        if not str(ts).isdigit() or not isinstance(day, dict): continue
        groups = {}
        for g, hours in list(day.items())[:max_groups]:
            if clean_group(g) and isinstance(hours, dict):
                groups[g] = {str(h): (hours.get(str(h)) if hours.get(str(h)) in CELLS else "yes") for h in range(1, 25)}
        if groups: data[str(ts)] = groups
    if not data: return {}
    today = fact.get("today")
    return {"data": data, "update": _s(fact.get("update"), 32) or "", "today": today if isinstance(today, int) else None}


def clean_preset(preset):
    """Only the group names are used."""
    names = (preset or {}).get("sch_names") if isinstance(preset, dict) else None
    if not isinstance(names, dict): return {}
    return {"sch_names": {g: _s(v, 40) or g for g, v in list(names.items())[:300] if clean_group(g)}}


def clean_house(info):
    if not isinstance(info, dict): return {}
    reasons = info.get("sub_type_reason")
    return {
        "sub_type": _s(info.get("sub_type"), 200) or "",
        "type": _s(str(info.get("type") or "0"), 4),
        "start_date": _s(info.get("start_date"), 32) or "",
        "end_date": _s(info.get("end_date"), 32) or "",
        "sub_type_reason": [g for g in (reasons if isinstance(reasons, list) else [])[:10] if clean_group(g)],
    }


def clean_houses(houses, limit=5000):
    if not isinstance(houses, dict): return {}
    return {k: clean_house(v) for k, v in list(houses.items())[:limit] if isinstance(k, str) and 0 < len(k) <= 40}


def clean_streets(streets, limit=20000):
    """{city: [street]} or [street]; names are plain short strings."""
    ok = lambda s: isinstance(s, str) and 0 < len(s) <= 150
    if isinstance(streets, list): return [s for s in streets[:limit] if ok(s)]
    if not isinstance(streets, dict): return {}
    out = {}
    for k, v in list(streets.items())[:limit]:
        if not ok(k): continue
        out[k] = [s for s in v[:limit] if ok(s)] if isinstance(v, list) else v if ok(v) or v is None else None
    return out


def next_interval(base_minutes, fails):
    """Normal refreshes every base minutes; after failures retry at 5, 10, 20... minutes, never
    later than base. ±10% so a fleet of installs doesn't hit DTEK on the same minute."""
    minutes = base_minutes if fails <= 0 else min(base_minutes, 5 * 2 ** (fails - 1))
    return timedelta(minutes=minutes * random.uniform(0.9, 1.1))
