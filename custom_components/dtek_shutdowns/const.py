DOMAIN = "dtek_shutdowns"
CONF_REGION = "region"
CONF_GROUP = "group"
CONF_CITY = "city"
CONF_STREET = "street"
CONF_HOUSE = "house_number"
CONF_AGENT_URL = "agent_url"
CONF_GROUP_BY_ADDRESS = "by_address"
CONF_GROUPS = "groups"                    # every group DTEK lists for the house
CONF_MAIN_GROUP = "main_group"
CONF_GROUP_MODE = "group_mode"
CONF_EXTRA_GROUPS = "extra_groups"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_USE_MIRROR = "use_mirror"

# Add-on hostname on HA's internal network: <repository hash>-dtek-agent. 05b03f46 is this
# repository; local- is a copy in /addons; localhost:8080 is a published port (agent <= 1.2)
DEFAULT_AGENT_URL = "http://05b03f46-dtek-agent:8080"
AGENT_HOSTS = [DEFAULT_AGENT_URL, "http://local-dtek-agent:8080", "http://localhost:8080"]
DEFAULT_INTERVAL = 60                     # minutes
GROUP_MODES = ["main", "any", "all"]

# name -> (site code, mirror file, address has a city field)
REGIONS = {
    "Kyiv City": ("kem", "kyiv", False),
    "Kyiv Region": ("krem", "kyiv-region", True),
    "Odesa Region": ("oem", "odesa", True),
    "Dnipro Region": ("dnem", "dnipro", True),
}
# Community copy of DTEK's schedules (github.com/Baskerville42/outage-data-ua), refreshed
# every few minutes. Queue schedules only, no addresses, but not behind DTEK's WAF
MIRROR_URL = "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/main/data/{}.json"

GROUP_LIST = [f"{q}.{s}" for q in [*range(1, 61), *range(1001, 1007)] for s in (1, 2)]
