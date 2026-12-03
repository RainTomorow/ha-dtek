"""python -m unittest discover -s tests   (no Home Assistant needed)"""
import base64
import importlib.util
import pathlib
import unittest
from datetime import datetime, timedelta

_p = pathlib.Path(__file__).parents[1] / "custom_components" / "dtek_shutdowns" / "schedule.py"
_spec = importlib.util.spec_from_file_location("schedule", _p)
S = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(S)

DAY = int(datetime(2026, 12, 3, tzinfo=S.KYIV_TZ).timestamp())


def day(**hours):
    """hours: h12="no" -> {"12": "no"}, the rest "yes"."""
    d = {str(h): "yes" for h in range(1, 25)}
    d.update({k[1:]: v for k, v in hours.items()})
    return d


def fact(groups, update="03.12.2026 16:32", ts=DAY):
    return {"data": {str(ts): groups}, "update": update, "today": ts}


def at(h, m=0): return datetime(2026, 12, 3, h, m, tzinfo=S.KYIV_TZ)


class Slots(unittest.TestCase):
    def test_halves(self):
        f = fact({"GPV4.2": day(h12="no", h13="first", h14="second", h15="maybe")})
        v = [s["value"] for s in S.build_slots(f, ["4.2"])]
        self.assertEqual(len(v), 48)
        self.assertEqual(v[22:30], [1, 1, 1, 0, 0, 1, 1, 1])  # 11:00-15:00
        self.assertEqual(sum(v), 6)

    def test_group_spelling(self):
        f = fact({"GPV14.1": day(h1="no")})
        self.assertEqual(S.build_slots(f, ["GPV14.1"]), S.build_slots(f, ["14.1"]))
        self.assertEqual(S.build_slots(f, ["9.9"]), [])

    def test_modes(self):
        f = fact({"GPV14.1": day(h10="no", h11="no"), "GPV22.1": day(h11="no", h12="no")})
        off = lambda mode: [i // 2 + 1 for i, s in enumerate(S.build_slots(f, ["14.1", "22.1"], mode)) if s["value"]][::2]
        self.assertEqual(off("main"), [10, 11])
        self.assertEqual(off("any"), [10, 11, 12])
        self.assertEqual(off("all"), [11])

    def test_transitions_and_now(self):
        slots = S.build_slots(fact({"GPV1.1": day(h12="no", h13="no", h20="second")}), ["1.1"])
        out, conn = S.transitions(slots, at(10))
        self.assertEqual([datetime.fromisoformat(t).hour for t in out], [11, 19])
        self.assertEqual([datetime.fromisoformat(t).strftime("%H:%M") for t in conn], ["13:00", "20:00"])
        self.assertEqual(S.slot_now(slots, at(11, 45)), 1)
        self.assertEqual(S.slot_now(slots, at(13, 5)), 0)
        self.assertIsNone(S.slot_now(slots, at(23, 59) + timedelta(hours=1)))

    def test_calendar_blocks(self):
        slots = S.build_slots(fact({"GPV1.1": day(h12="no", h13="no", h20="second", h24="no")}), ["1.1"])
        b = [(s.strftime("%H:%M"), e.strftime("%d %H:%M")) for s, e in S.outage_blocks(slots)]
        self.assertEqual(b, [("11:00", "03 13:00"), ("19:30", "03 20:00"), ("23:00", "04 00:00")])

    def test_two_days(self):
        tomorrow = DAY + 86400
        f = {"data": {str(DAY): {"GPV1.1": day(h24="no")}, str(tomorrow): {"GPV1.1": day(h1="no")}}, "update": "x"}
        self.assertEqual(len(S.outage_blocks(S.build_slots(f, ["1.1"]))), 1)  # 23:00 -> 01:00 is one outage


class Freshness(unittest.TestCase):
    def test_newer(self):
        a, b = fact({}, "03.12.2026 11:18"), fact({}, "03.12.2026 16:57")
        a["data"][str(DAY)] = b["data"][str(DAY)] = {"GPV1.1": day()}
        self.assertIs(S.newer_fact(a, b), b)
        self.assertIs(S.newer_fact(b, a), b)
        self.assertIs(S.newer_fact({}, a), a)
        self.assertIs(S.newer_fact(a, {}), a)

    def test_times(self):
        self.assertEqual(S.parse_dtek_time("14:30 03.12.2026"), at(14, 30))
        self.assertEqual(S.parse_dtek_time("03.12.2026 14:30"), at(14, 30))
        self.assertIsNone(S.parse_dtek_time("-"))


class Houses(unittest.TestCase):
    def test_find(self):
        houses = {"12А": {"sub_type_reason": ["GPV14.1", "GPV22.1"]}, "14/2": {"sub_type_reason": []}}
        self.assertEqual(S.house_groups(S.find_house(houses, "12a")), ["14.1", "22.1"])  # latin a
        self.assertEqual(S.find_house(houses, "14-2"), {"sub_type_reason": []})
        self.assertIsNone(S.find_house(houses, "16"))

    def test_group_names(self):
        f = fact({"GPV10.1": day(), "GPV2.1": day()})
        self.assertEqual(S.group_names(f, {"sch_names": {"GPV1.1": "Черга 1.1"}}), ["1.1", "2.1", "10.1"])


class Untrusted(unittest.TestCase):
    """A hacked page, agent or mirror must not get arbitrary data into HA."""
    def test_fact(self):
        bad = {"data": {str(DAY): {"GPV1.1": day(h3="<script>", h4="no"), "<img onerror>": day(), "GPV2.1": "x"},
                        "x": {"GPV1.1": day()}, "1": [1]},
               "update": "u" * 1000, "today": "evil", "extra": {"a": 1}}
        f = S.clean_fact(bad)
        self.assertEqual(set(f), {"data", "update", "today"})
        self.assertEqual(list(f["data"]), [str(DAY)])
        self.assertEqual(list(f["data"][str(DAY)]), ["GPV1.1"])
        self.assertEqual(f["data"][str(DAY)]["GPV1.1"]["3"], "yes")
        self.assertEqual(f["data"][str(DAY)]["GPV1.1"]["4"], "no")
        self.assertEqual(len(f["update"]), 32)
        self.assertIsNone(f["today"])
        for junk in (None, [], "x", {"data": []}, {"data": {}}): self.assertEqual(S.clean_fact(junk), {})

    def test_house(self):
        h = S.clean_house({"sub_type": "x" * 999, "type": 2, "start_date": ["no"], "sub_type_reason": ["GPV4.2", "javascript:", 5], "cek": {"a": 1}})
        self.assertEqual(h, {"sub_type": "x" * 200, "type": "2", "start_date": "", "end_date": "", "sub_type_reason": ["GPV4.2"]})
        hs = S.clean_houses({"12": {}, "y" * 50: {}, 7: {}})
        self.assertEqual(list(hs), ["12"])

    def test_streets(self):
        self.assertEqual(S.clean_streets({"м. Київ": ["вул. А", 5, "z" * 500], 3: ["x"]}), {"м. Київ": ["вул. А"]})
        self.assertEqual(S.clean_streets(["вул. А", None]), ["вул. А"])
        self.assertEqual(S.clean_streets("nope"), {})

    def test_preset(self):
        self.assertEqual(S.clean_preset({"sch_names": {"GPV1.1": "Черга 1.1", "bad": "x"}, "data": {}}), {"sch_names": {"GPV1.1": "Черга 1.1"}})


class Requests(unittest.TestCase):
    def test_csrf(self):
        raw = 'abc123a:2:{i:0;s:14:"_csrf-dtek-oem";i:1;s:32:"XHNE1nEkQMQXs2CXHNE1nEkQMQXs2C12";}'
        tok = S.csrf_from_cookie(raw)
        self.assertEqual(tok, "XHNE1nEkQMQXs2CXHNE1nEkQMQXs2C12")
        b = base64.b64decode(S.mask_csrf(tok).replace("-", "+").replace("_", "/"))
        mask, x = b[:32], b[32:]
        self.assertEqual(bytes(m ^ c for m, c in zip(mask, x)).decode(), tok)

    def test_backoff(self):
        mins = lambda f: S.next_interval(60, f).total_seconds() / 60
        for f, want in ((0, 60), (1, 5), (2, 10), (3, 20), (4, 40), (5, 60), (9, 60)):
            self.assertTrue(want * 0.9 <= mins(f) <= want * 1.1, (f, mins(f)))


if __name__ == "__main__":
    unittest.main()
