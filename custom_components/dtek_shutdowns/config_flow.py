import re
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector, SelectSelectorConfig, SelectSelectorMode, NumberSelector, NumberSelectorConfig, NumberSelectorMode,
)
from .api import DtekApi
from .const import (
    DOMAIN, CONF_REGION, CONF_GROUP, CONF_CITY, CONF_STREET, CONF_HOUSE, CONF_AGENT_URL, CONF_GROUP_BY_ADDRESS,
    CONF_GROUPS, CONF_MAIN_GROUP, CONF_GROUP_MODE, CONF_EXTRA_GROUPS, CONF_UPDATE_INTERVAL, CONF_USE_MIRROR,
    DEFAULT_AGENT_URL, DEFAULT_INTERVAL, GROUP_LIST, GROUP_MODES, REGIONS,
)
from .schedule import find_house, group_names, house_groups

PREFIX = re.compile(r"^(м|с|смт|сщ|селище|село|місто|вул|вулиця|пров|провулок|просп|проспект|бульв|бульвар|пл|площа|узвіз|шосе|тупик)\.?\s+", re.I)

def _key(s): return PREFIX.sub("", str(s).strip()).replace("’", "'").casefold()

def _match(value, options):
    """What the user typed or picked -> DTEK's own spelling ("Подільськ" -> "м. Подільськ")."""
    if value in options: return value
    hits = [o for o in options if _key(o) == _key(value)]
    return hits[0] if len(hits) == 1 else None

def _select(options, custom=True):
    opts = [o if isinstance(o, dict) else {"value": o, "label": o} for o in options]
    return SelectSelector(SelectSelectorConfig(options=opts, custom_value=custom, mode=SelectSelectorMode.DROPDOWN, sort=False))

def _groups_select(names, multiple=False):
    return SelectSelector(SelectSelectorConfig(options=names, multiple=multiple, mode=SelectSelectorMode.DROPDOWN))


class DtekConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self):
        self.data, self.api, self.streets, self.houses, self.fact = {}, None, None, {}, {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry): return DtekOptionsFlow()

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            self.data = {CONF_NAME: user_input.get(CONF_NAME) or "Home", CONF_REGION: user_input[CONF_REGION], CONF_AGENT_URL: user_input.get(CONF_AGENT_URL) or ""}
            await self.async_set_unique_id(self.data[CONF_NAME])
            self._abort_if_unique_id_configured()
            self.api = DtekApi(self.hass, self.data[CONF_REGION], self.data[CONF_AGENT_URL])
            if user_input["setup"] == "group": return await self.async_step_group()
            try: self.streets = await self.api.streets()
            except Exception:  # noqa: BLE001 - blocked, agent down or too old: type it in
                return await self.async_step_manual()
            return await (self.async_step_city() if REGIONS[self.data[CONF_REGION]][2] else self.async_step_street())

        sch = vol.Schema({
            vol.Optional(CONF_NAME, default="Home"): str,
            vol.Required(CONF_REGION, default="Kyiv City"): vol.In(list(REGIONS)),
            vol.Optional(CONF_AGENT_URL, default=DEFAULT_AGENT_URL): str,
            vol.Required("setup", default="address"): SelectSelector(SelectSelectorConfig(options=["address", "group"], translation_key="setup")),
        })
        return self.async_show_form(step_id="user", data_schema=sch)

    async def async_step_city(self, user_input=None):
        errors = {}
        if user_input is not None:
            city = _match(user_input[CONF_CITY], list(self.streets))
            if city: self.data[CONF_CITY] = city; return await self.async_step_street()
            errors[CONF_CITY] = "unknown_city"
        return self.async_show_form(step_id="city", data_schema=vol.Schema({vol.Required(CONF_CITY): _select(sorted(self.streets, key=_key))}), errors=errors)

    async def async_step_street(self, user_input=None):
        errors = {}
        streets = self.streets.get(self.data.get(CONF_CITY, ""), []) or self.streets.get("", [])
        if user_input is not None:
            street = _match(user_input[CONF_STREET], streets)
            if street:
                self.data[CONF_STREET] = street
                try: self.houses, self.fact = await self.api.houses(self.data.get(CONF_CITY), street)
                except Exception:  # noqa: BLE001
                    self.houses = {}
                return await self.async_step_house()
            errors[CONF_STREET] = "unknown_street"
        return self.async_show_form(step_id="street", data_schema=vol.Schema({vol.Required(CONF_STREET): _select(sorted(streets, key=_key))}), errors=errors,
                                    description_placeholders={"city": self.data.get(CONF_CITY) or "Київ"})

    async def async_step_house(self, user_input=None):
        if user_input is not None:
            self.data[CONF_HOUSE] = user_input[CONF_HOUSE].strip()
            groups = house_groups(find_house(self.houses, self.data[CONF_HOUSE]))
            self.data[CONF_GROUP], self.data[CONF_GROUPS] = CONF_GROUP_BY_ADDRESS, groups
            if not groups: return await self.async_step_group()
            if len(groups) > 1: return await self.async_step_groups()
            return await self._finish()
        opts = [{"value": h, "label": f"{h}  ({', '.join(house_groups(i)) or '?'})"} for h, i in self.houses.items()]
        opts.sort(key=lambda o: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", o["value"])])
        return self.async_show_form(step_id="house", data_schema=vol.Schema({vol.Required(CONF_HOUSE): _select(opts) if opts else str}),
                                    description_placeholders={"street": self.data[CONF_STREET]})

    async def async_step_groups(self, user_input=None):
        """House on several lines: which one is "the" group, and how to combine them."""
        groups = self.data[CONF_GROUPS]
        if user_input is not None:
            self.data.update(user_input)
            return await self._finish()
        return self.async_show_form(step_id="groups", data_schema=vol.Schema({
            vol.Required(CONF_MAIN_GROUP, default=groups[0]): _groups_select(groups),
            vol.Required(CONF_GROUP_MODE, default="main"): SelectSelector(SelectSelectorConfig(options=GROUP_MODES, translation_key="group_mode")),
        }), description_placeholders={"groups": ", ".join(groups)})

    async def async_step_group(self, user_input=None):
        """Group by hand: setup without an address, or DTEK didn't name one for the house."""
        if user_input is not None:
            if self.data.get(CONF_GROUP) == CONF_GROUP_BY_ADDRESS:   # address known, group from the user
                self.data[CONF_GROUPS] = [user_input[CONF_GROUP]]
            else: self.data[CONF_GROUP] = user_input[CONF_GROUP]
            return await self._finish()
        names = group_names(self.fact)
        if not names:
            try: names = group_names(*(await self.api.mirror()))
            except Exception:  # noqa: BLE001
                names = []
        return self.async_show_form(step_id="group", data_schema=vol.Schema({vol.Required(CONF_GROUP): _groups_select(names or GROUP_LIST)}))

    async def async_step_manual(self, user_input=None):
        """DTEK and the agent both unreachable: the old free-text form."""
        if user_input is not None:
            self.data.update(user_input)
            return await self._finish()
        g_opts = [CONF_GROUP_BY_ADDRESS, *GROUP_LIST]
        return self.async_show_form(step_id="manual", data_schema=vol.Schema({
            vol.Required(CONF_GROUP, default=CONF_GROUP_BY_ADDRESS): vol.In(g_opts),
            vol.Optional(CONF_CITY): str, vol.Optional(CONF_STREET): str, vol.Optional(CONF_HOUSE): str,
        }))

    async def _finish(self):
        if self.api: await self.api.close()
        return self.async_create_entry(title=self.data[CONF_NAME], data=self.data)


class DtekOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        if user_input is not None:
            user_input[CONF_UPDATE_INTERVAL] = int(user_input[CONF_UPDATE_INTERVAL])
            return self.async_create_entry(data=user_input)
        c = {**self.config_entry.data, **self.config_entry.options}
        groups = c.get(CONF_GROUPS) or []
        fields = {
            vol.Required(CONF_UPDATE_INTERVAL, default=c.get(CONF_UPDATE_INTERVAL, DEFAULT_INTERVAL)):
                NumberSelector(NumberSelectorConfig(min=5, max=240, step=5, unit_of_measurement="min", mode=NumberSelectorMode.BOX)),
            vol.Optional(CONF_AGENT_URL, default=c.get(CONF_AGENT_URL) or ""): str,
            vol.Required(CONF_USE_MIRROR, default=c.get(CONF_USE_MIRROR, True)): bool,
            vol.Required(CONF_GROUP_MODE, default=c.get(CONF_GROUP_MODE, "main")): SelectSelector(SelectSelectorConfig(options=GROUP_MODES, translation_key="group_mode")),
        }
        if len(groups) > 1:
            fields[vol.Required(CONF_MAIN_GROUP, default=c.get(CONF_MAIN_GROUP) or groups[0])] = _groups_select(groups)
        fields[vol.Optional(CONF_EXTRA_GROUPS, default=c.get(CONF_EXTRA_GROUPS) or [])] = _groups_select(GROUP_LIST, multiple=True)
        return self.async_show_form(step_id="init", data_schema=vol.Schema(fields))
