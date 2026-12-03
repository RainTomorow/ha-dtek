import logging
from dataclasses import dataclass, field
from datetime import datetime

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import DtekApi, DtekError
from .const import (
    DOMAIN, CONF_REGION, CONF_GROUP, CONF_CITY, CONF_STREET, CONF_HOUSE, CONF_AGENT_URL,
    CONF_GROUP_BY_ADDRESS, CONF_GROUPS, CONF_MAIN_GROUP, CONF_GROUP_MODE, CONF_EXTRA_GROUPS,
    CONF_UPDATE_INTERVAL, CONF_USE_MIRROR, DEFAULT_AGENT_URL, DEFAULT_INTERVAL,
)
from .schedule import (
    KYIV_TZ, build_slots, house_groups, newer_fact, next_interval, norm_group,
    parse_dtek_time, slot_now, transitions,
)

_LOGGER = logging.getLogger(__name__)


@dataclass
class DtekState:
    schedule: list
    current_power: str
    current_group: str
    outage_type: str
    message_start: str
    message_end: str
    last_update: str
    next_outages: list
    next_connections: list
    groups: list = field(default_factory=list)
    source: str = "-"
    schedule_update: str = "-"
    stale: bool = False


class DtekCoordinator(DataUpdateCoordinator[DtekState]):
    def __init__(self, hass, entry):
        self.entry = entry
        self.config = {**entry.data, **entry.options}
        self.base_minutes = int(self.config.get(CONF_UPDATE_INTERVAL) or DEFAULT_INTERVAL)
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=next_interval(self.base_minutes, 0))
        self.api = DtekApi(hass, self.config.get(CONF_REGION), self.config.get(CONF_AGENT_URL, DEFAULT_AGENT_URL))
        self.region_code = self.api.code
        self.by_address = self.config.get(CONF_GROUP) == CONF_GROUP_BY_ADDRESS
        self.fails = 0
        # last good answers; saved so a restart doesn't start from "Unknown"
        self.cache = {"fact": {}, "preset": {}, "house": None, "groups": [], "source": "-", "at": None}
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")

    async def async_load(self):
        saved = await self.store.async_load()
        if saved: self.cache.update(saved)
        elif self.by_address and not self.config.get(CONF_GROUPS):
            # entry from 2.1: the group only lived in the Group sensor; start from it until DTEK answers
            eid = er.async_get(self.hass).async_get_entity_id("sensor", DOMAIN, f"{self.config.get('name')}_group")
            st = self.hass.states.get(eid) if eid else None
            if st and st.state not in ("Unknown", "unknown", "unavailable"): self.cache["groups"] = [norm_group(st.state)]

    def _save(self):
        self.store.async_delay_save(lambda: self.cache, 10)

    async def _async_update_data(self) -> DtekState:
        c = self.config
        fact, preset, info, source = {}, {}, None, None
        try:
            fact, preset, info = await self.api.fetch(c.get(CONF_CITY), c.get(CONF_STREET) if self.by_address else None, c.get(CONF_HOUSE))
            source = self.api.last_source
        except Exception as e:  # noqa: BLE001 - every failure ends in the mirror / cache below
            _LOGGER.warning("DTEK %s unreachable: %s", self.region_code, e)

        if c.get(CONF_USE_MIRROR, True):
            try:
                m_fact, m_preset = await self.api.mirror()
                best = newer_fact(fact, m_fact)
                if best is not fact: fact, source = best, "Mirror"
                preset = preset or m_preset
            except Exception as e:  # noqa: BLE001
                _LOGGER.debug("mirror: %s", e)

        if not fact.get("data") and info is None:
            self.fails += 1
            self.update_interval = next_interval(self.base_minutes, self.fails)
            if self.cache["fact"] or self.cache["house"]:
                return self._state(stale=True)
            raise UpdateFailed("no DTEK, agent or mirror data")

        self.fails = 0
        self.update_interval = next_interval(self.base_minutes, 0)
        if fact.get("data"): self.cache["fact"] = fact
        if preset: self.cache["preset"] = preset
        if info is not None:
            self.cache["house"] = info
            if house_groups(info): self.cache["groups"] = house_groups(info)
        self.cache["source"], self.cache["at"] = source or "-", datetime.now(KYIV_TZ).isoformat()
        self._save()
        return self._state()

    def groups(self):
        """Groups to follow, main first."""
        c = self.config
        if self.by_address: gs = list(self.cache["groups"] or c.get(CONF_GROUPS) or [])
        else: gs = [norm_group(c.get(CONF_GROUP))]
        main = norm_group(c.get(CONF_MAIN_GROUP))
        if main in gs: gs.remove(main); gs.insert(0, main)
        for g in c.get(CONF_EXTRA_GROUPS) or []:
            if norm_group(g) not in gs: gs.append(norm_group(g))
        return [g for g in gs if g]

    def _state(self, stale=False):
        now = datetime.now(KYIV_TZ)
        groups = self.groups()
        slots = build_slots(self.cache["fact"], groups, self.config.get(CONF_GROUP_MODE, "main"))
        out, conn = transitions(slots, now)

        power, out_type, ms, me = "Unknown", "Scheduled", "-", "-"
        info = self.cache["house"] or {}
        if info:
            stype, htype = str(info.get("sub_type") or ""), str(info.get("type") or "0")
            start, end = info.get("start_date") or "-", info.get("end_date") or "-"
            if "Стабілізаційн" in stype: ms, me = start, end
            elif htype == "2" or "Екстренні" in stype or "Аварійне" in stype: out_type, ms, me = "Emergency", start, end
            elif htype == "1": out_type, ms, me = "Planned", start, end
            t0, t1 = parse_dtek_time(ms), parse_dtek_time(me)
            # a message only means "off" while it lasts; the cache can outlive it
            if ms != "-" and (not t0 or t0 <= now) and (not t1 or now < t1): power = "Off"
            elif ms == "-": power = "On"
        now_slot = slot_now(slots, now)
        if power != "Off" and out_type == "Scheduled" and now_slot is not None: power = "Off" if now_slot else "On"

        at = self.cache.get("at")
        return DtekState(
            schedule=slots, current_power=power, current_group=groups[0] if groups else "Unknown",
            outage_type=out_type, message_start=ms, message_end=me,
            last_update=datetime.fromisoformat(at).strftime("%H:%M %d.%m.%Y") if at else "Failed",
            next_outages=out, next_connections=conn, groups=groups,
            source=self.cache.get("source") or "-",
            schedule_update=(self.cache["fact"] or {}).get("update") or "-",
            stale=stale,
        )

    def outage_now(self):
        return self.data is not None and self.data.current_power == "Off"
