from datetime import datetime
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.device_registry import DeviceEntryType
from .const import DOMAIN
from .schedule import KYIV_TZ, outage_blocks

async def async_setup_entry(hass, config_entry, async_add_entities):
    async_add_entities([DtekCalendar(hass.data[DOMAIN][config_entry.entry_id], config_entry.data.get("name", "Home"))])

class DtekCalendar(CoordinatorEntity, CalendarEntity):
    """Scheduled outages of the published days (today, tomorrow once DTEK posts it)."""
    def __init__(self, coordinator, name):
        super().__init__(coordinator)
        self._attr_name = f"{name} Outages"
        self._attr_unique_id = f"{coordinator.config.get('name')}_calendar"

    def _events(self):
        groups = ", ".join(self.coordinator.data.groups) or "?"
        return [CalendarEvent(start=s, end=e, summary="Power outage", description=f"Group {groups}") for s, e in outage_blocks(self.coordinator.data.schedule)]

    @property
    def event(self):
        now = datetime.now(KYIV_TZ)
        return next((e for e in self._events() if e.end > now), None)

    async def async_get_events(self, hass, start_date, end_date):
        return [e for e in self._events() if e.end > start_date and e.start < end_date]

    @property
    def device_info(self): return {"identifiers": {(DOMAIN, self.coordinator.config.get("name"))}, "name": self.coordinator.config.get("name", "DTEK"), "manufacturer": "DTEK", "model": self.coordinator.region_code, "entry_type": DeviceEntryType.SERVICE}
