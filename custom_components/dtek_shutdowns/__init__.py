import time

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv

from .const import DOMAIN
from .coordinator import DtekCoordinator

PLATFORMS = ["sensor", "binary_sensor", "calendar"]
REFRESH_COOLDOWN = 60  # s; the button is not a way to hammer DTEK

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict):
    async def refresh(call: ServiceCall):
        coords = hass.data.get(DOMAIN, {})
        wanted = call.data.get("config_entry_id")
        if wanted and wanted not in coords: raise HomeAssistantError(f"No DTEK entry {wanted}")
        for eid, coord in coords.items():
            if wanted and eid != wanted: continue
            if time.monotonic() - getattr(coord, "manual_refresh_at", -REFRESH_COOLDOWN) < REFRESH_COOLDOWN: continue
            coord.manual_refresh_at = time.monotonic()
            await coord.async_refresh()

    hass.services.async_register(DOMAIN, "refresh", refresh, schema=vol.Schema({vol.Optional("config_entry_id"): cv.string}))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    coordinator = DtekCoordinator(hass, entry)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok: await hass.data[DOMAIN].pop(entry.entry_id).api.close()
    return unload_ok
