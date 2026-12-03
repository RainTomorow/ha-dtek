from homeassistant.components.binary_sensor import BinarySensorEntity, BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.device_registry import DeviceEntryType
from .const import DOMAIN

async def async_setup_entry(hass, config_entry, async_add_entities):
    async_add_entities([DtekOutage(hass.data[DOMAIN][config_entry.entry_id], config_entry.data.get("name", "Home"))])

class DtekOutage(CoordinatorEntity, BinarySensorEntity):
    """On while the house has no power by DTEK: a schedule slot or an outage message."""
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:transmission-tower-off"

    def __init__(self, coordinator, name):
        super().__init__(coordinator)
        self._attr_name = f"{name} Outage"
        self._attr_unique_id = f"{coordinator.config.get('name')}_outage"
    @property
    def is_on(self): return self.coordinator.outage_now()
    @property
    def extra_state_attributes(self):
        d = self.coordinator.data
        return {"outage_type": d.outage_type, "until": d.next_connections[0] if d.next_connections else None, "groups": d.groups}
    @property
    def device_info(self): return {"identifiers": {(DOMAIN, self.coordinator.config.get("name"))}, "name": self.coordinator.config.get("name", "DTEK"), "manufacturer": "DTEK", "model": self.coordinator.region_code, "entry_type": DeviceEntryType.SERVICE}
