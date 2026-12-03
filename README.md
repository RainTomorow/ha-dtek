# DTEK Shutdowns Integration

Custom Home Assistant integration for monitoring electricity outages (scheduled and emergency) from DTEK networks in Ukraine.

## Disclaimer
This component is an **unofficial** integration and is not affiliated with, endorsed by, or supported by DTEK. 
All data regarding schedules and outages is retrieved from the official DTEK websites and remains the intellectual property of the respective DTEK regional operators.

**Supports:** Kyiv City, Kyiv Region, Odesa Region, Dnipro Region.

## Features
- **Light by default:** Talks to DTEK's own ajax endpoint with a plain HTTP request (a few KB, no browser). Only when DTEK's WAF says no does it fall back to:
  - the **Playwright Agent Add-on**, which makes the very same requests from inside a real browser page;
  - the old `cloudscraper` / `curl_cffi` scraping;
  - a **GitHub mirror** of the queue schedules ([outage-data-ua](https://github.com/Baskerville42/outage-data-ua)), so the schedule keeps working even when DTEK is down or blocks everything. It's also used when it's fresher than what DTEK gave us.
- **Pick your address from lists:** town, street and house come from DTEK's own address lists, and each house shows its group(s) right in the list.
- **Houses on several lines:** pick the main group, and whether power counts as off when the main / any / all of the groups are off. You can also follow extra groups.
- **Outage binary sensor and calendar:** `binary_sensor.home_outage` is on while there's no power by DTEK, `calendar.home_outages` has the outages of today (and tomorrow once DTEK posts it).
- **Survives restarts:** the last good schedule is saved, so after a reboot the sensors show it right away instead of "Unknown".
- **Backs off when failing:** retries after 5, 10, 20... minutes instead of hammering DTEK, normal refreshes get a bit of random jitter.
- **Emergency Alerts:** Distinguishes between "Scheduled", "Planned" and "Emergency" outages.
- **Visual Graph:** Optimized configuration for ApexCharts Card.

## Architecture
1. **The Integration** asks DTEK directly (one request per refresh).
2. If the WAF blocks it, **the Add-on** spins up a headless browser, passes the WAF check, makes the same request from the page and returns clean JSON.
3. If the Add-on fails too (or isn't installed), the integration tries the old python scrapers.
4. Whatever happens, the GitHub mirror still has the queue schedules.

In my experience Odesa and Dnipro answer plain requests fine, Kyiv City and Kyiv Region mostly need the Add-on (it depends on the WAF's mood and your IP).

## Installation

### 1. Install the Add-on (Recommended for Kyiv)
*Requires Home Assistant OS or Supervised.*
1. Go to **Settings** > **Add-ons** > **Add-on Store**.
2. Click the three dots (top right) > **Repositories**.
3. Add the URL of this repository.
4. Install **DTEK Playwright Agent** (this may take a while).
5. Click **Start** (Watchdog is recommended).
6. Make sure you have enough free RAM (at least 300mb I think) as this agent basically launches a browser for a short time

### 2. Install the Integration
1. Go to **HACS** > **Integrations**.
2. Click the three dots (top right) > **Custom repositories**.
3. Add the URL of this repository.
4. Category: **Integration**.
5. Click **Add**, find "DTEK Shutdowns" in the list, and install.
6. Restart Home Assistant.

## Configuration
1. Go to **Settings** > **Devices & Services**.
2. Click **Add Integration** and search for **DTEK Shutdowns**.
3. Select your **Region**.
4. **Agent URL**: Leave the default (`http://05b03f46-dtek-agent:8080`, the Add-on's hostname inside Home Assistant) if using the Add-on, empty if you don't have it. Old `localhost:8080` entries keep working, the integration finds the Add-on by itself.
5. **Find my group**:
   - **By address (Recommended):** pick your town (not for Kyiv City), street and house from the lists. Typing a part of the name filters them. If the house is on several lines you'll be asked about the main group.
   - **I know my group:** pick it from the list (e.g. 4.1).
   - If DTEK's lists can't be loaded at all you get the old form to type the address in.

### Options
**Configure** on the integration:
- **Refresh every** — 60 minutes by default (5-240). Shorter is nicer but more requests means more WAF trouble, especially in Kyiv where every refresh might start the browser.
- **Agent URL**
- **GitHub mirror** — on by default.
- **Several groups:** main group, mode (main / any / all), extra groups to follow.

### Refresh service
`dtek_shutdowns.refresh` fetches right now (all entries, or one by `config_entry_id`). At most once a minute per entry.

### Entities
| Entity | |
|---|---|
| `sensor.home_schedule` | `Active` / `No Data`, the 30-minute slots are in the `schedule` attribute |
| `sensor.home_status` | `On` / `Off` |
| `sensor.home_group` | main group, all of them in `groups` |
| `sensor.home_outage_type` | `Scheduled` / `Planned` / `Emergency` |
| `sensor.home_message_start` / `_end` | DTEK's outage message for the house |
| `sensor.home_last_update` | last successful fetch; `source` (DTEK / Agent / Scraper / Mirror), `schedule_update`, `stale` |
| `sensor.home_next_outage_1..4` / `next_connection_1..4` | upcoming changes |
| `binary_sensor.home_outage` | on = no power by DTEK |
| `calendar.home_outages` | scheduled outages |

> **Note on Refresh Rates:** Data refreshes every hour by default to respect the DTEK servers and avoid IP bans.

## Security
DTEK's site got hacked once already, so the less of it runs on your box the better:
- Plain requests only read JSON, nothing from the site gets executed. That's every refresh in Odesa/Dnipro.
- Everything that comes back (from DTEK, the Add-on or the mirror) is checked before it gets into HA: known fields only, schedule cells from DTEK's fixed list, group names like `4.1`, short strings, 4 MB max per answer.
- The Add-on (1.3.0+):
  - has no access to your `/config` (older versions mapped it read-write for no reason);
  - runs as a normal user, with Chromium's sandbox when the kernel allows it;
  - **strict mode (default):** before the browser sees DTEK's page, every script is cut out of it except the WAF's challenge script, plus inline handlers, frames and plugins, and a Content-Security-Policy that only allows that one script goes on top. DTEK's own JS isn't needed for anything (the CSRF token is a `<meta>`, the requests are ours). So even if the site gets hacked again, its scripts don't run on your box;
  - V8 runs without JIT and WebAssembly (`--jitless`), WebGL/WebRTC are off: most browser exploits need one of those;
  - lets the page talk only to DTEK and its WAF, so a hacked page can't load stuff from elsewhere or reach anything in your LAN;
  - checks certificates;
  - only takes the four regions and DTEK's three ajax methods, so nobody can point it at another site;
  - has no port open to your LAN anymore, Home Assistant talks to it over its internal network.

**Relaxed mode** (Add-on option, off by default): if the WAF won't accept the stripped page, the agent just gives up and the integration keeps the queue schedule from the GitHub mirror (you lose DTEK's per-house messages). With relaxed mode on it retries with the page as DTEK serves it, scripts and all. Only turn it on if you're in Kyiv, need the house messages and strict mode keeps failing.

## Known Issues
1. Sometimes integration/addon need to be launched manually on system boot (maybe it's just my slow hardware)
2. Kyiv's address lists need the Add-on 1.2.0 (older ones still work for the schedule, you just get the typed-in address form)

## Dashboard Card
Recommended configuration for [ApexCharts Card](https://github.com/RomRider/apexcharts-card). 
This configuration pushes time labels **below** the chart and staggers them into two rows (Outages on bottom, Connections on top) to prevent overlapping.

<img width="464" height="521" alt="Outage schedule card" src="docs/known-issue.png" />


### Today
```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Today
  show_states: false
graph_span: 24h
stacked: true
span:
  start: day
now:
  show: true
  label: ""
  color: "#304ffe"
apex_config:
  chart:
    height: 80px
  stroke:
    curve: stepline
    width: 0
  legend:
    show: false
  grid:
    show: false
    padding:
      left: 10
      right: 10
      bottom: 40
  xaxis:
    axisBorder:
      show: false
    axisTicks:
      show: false
    labels:
      show: false
    tooltip:
      enabled: false
  yaxis:
    show: false
    labels:
      show: false
  dataLabels:
    enabled: true
    background:
      enabled: false
    dropShadow:
      enabled: true
      top: 1
      left: 1
      blur: 0
      color: "#000000"
      opacity: 1
    style:
      colors:
        - "#ffffff"
      fontSize: 12px
      fontWeight: "900"
    offsetY: 25
    formatter: |
      EVAL:function(value, { w, seriesIndex, dataPointIndex }) {
        if (seriesIndex < 2) return "";
        let timestamp = w.globals.seriesX[seriesIndex][dataPointIndex];
        let date = new Date(timestamp);
        if (date.getHours() === 0 && date.getMinutes() === 0) return "";
        return date.toLocaleTimeString('uk-UA', { hour: '2-digit', minute: '2-digit' });
      }
series:
  - entity: sensor.home_schedule
    name: Power
    color: "#4caf50"
    type: area
    opacity: 1
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); today.setHours(0,0,0,0);
      let endToday = new Date(today); endToday.setHours(23,59,59,999);
      return schedule.map(item => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          return [d.getTime(), item.value === 0 ? 1 : 0];
        }
        return null;
      }).filter(i => i);
    show:
      datalabels: false
  - entity: sensor.home_schedule
    name: Outage
    color: "#f44336"
    type: area
    opacity: 1
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); today.setHours(0,0,0,0);
      let endToday = new Date(today); endToday.setHours(23,59,59,999);
      return schedule.map(item => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          return [d.getTime(), item.value === 1 ? 1 : 0];
        }
        return null;
      }).filter(i => i);
    show:
      datalabels: false
  - entity: sensor.home_schedule
    name: To Red
    type: line
    color: transparent
    stroke_width: 0
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); today.setHours(0,0,0,0);
      let endToday = new Date(today); endToday.setHours(23,59,59,999);
      let points = [];
      let lastVal = null;
      schedule.sort((a,b) => new Date(a.start) - new Date(b.start));
      schedule.forEach((item) => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          if (lastVal !== null && item.value !== lastVal && item.value === 1) {
            points.push([d.getTime(), 0]);  // Bottom Row
          }
          lastVal = item.value;
        }
      });
      return points;
    show:
      datalabels: true
  - entity: sensor.home_schedule
    name: To Green
    type: line
    color: transparent
    stroke_width: 0
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); today.setHours(0,0,0,0);
      let endToday = new Date(today); endToday.setHours(23,59,59,999);
      let points = [];
      let lastVal = null;
      schedule.sort((a,b) => new Date(a.start) - new Date(b.start));
      schedule.forEach((item) => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          if (lastVal !== null && item.value !== lastVal && item.value === 0) {
            points.push([d.getTime(), 0.25]); // Top Row
          }
          lastVal = item.value;
        }
      });
      return points;
    show:
      datalabels: true
yaxis:
  - show: false
    min: 0
    max: 1
```

### Tomorrow
```yaml
type: custom:apexcharts-card
header:
  show: true
  title: Tomorrow
  show_states: false
graph_span: 24h
stacked: true
span:
  start: day
  offset: +1d
apex_config:
  chart:
    height: 80px
  stroke:
    curve: stepline
    width: 0
  legend:
    show: false
  grid:
    show: false
    padding:
      left: 10
      right: 10
  xaxis:
    axisBorder:
      show: false
    axisTicks:
      show: false
    labels:
      show: false
    tooltip:
      enabled: false
  yaxis:
    show: false
    labels:
      show: false
  dataLabels:
    enabled: true
    background:
      enabled: false
    dropShadow:
      enabled: true
      top: 1
      left: 1
      blur: 0
      color: "#000000"
      opacity: 1
    style:
      colors:
        - "#ffffff"
      fontSize: 12px
      fontWeight: "900"
    offsetY: -2
    formatter: |
      EVAL:function(value, { w, seriesIndex, dataPointIndex }) {
        if (seriesIndex < 2) return "";
        let timestamp = w.globals.seriesX[seriesIndex][dataPointIndex];
        let date = new Date(timestamp);
        if (date.getHours() === 0 && date.getMinutes() === 0) return "";
        return date.toLocaleTimeString('uk-UA', { hour: '2-digit', minute: '2-digit' });
      }
series:
  - entity: sensor.home_schedule
    name: Power
    color: "#4caf50"
    type: area
    opacity: 1
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); 
      today.setDate(today.getDate() + 1); 
      today.setHours(0,0,0,0);
      let endToday = new Date(today); 
      endToday.setHours(23,59,59,999);
      return schedule.map(item => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          return [d.getTime(), item.value === 0 ? 1 : 0];
        }
        return null;
      }).filter(i => i);
    show:
      datalabels: false
  - entity: sensor.home_schedule
    name: Outage
    color: "#f44336"
    type: area
    opacity: 1
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); 
      today.setDate(today.getDate() + 1); 
      today.setHours(0,0,0,0);
      let endToday = new Date(today); 
      endToday.setHours(23,59,59,999);
      return schedule.map(item => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          return [d.getTime(), item.value === 1 ? 1 : 0];
        }
        return null;
      }).filter(i => i);
    show:
      datalabels: false
  - entity: sensor.home_schedule
    name: To Red
    type: line
    color: transparent
    stroke_width: 0
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); 
      today.setDate(today.getDate() + 1); 
      today.setHours(0,0,0,0);
      let endToday = new Date(today); 
      endToday.setHours(23,59,59,999);
      let points = [];
      let lastVal = null;
      schedule.sort((a,b) => new Date(a.start) - new Date(b.start));
      schedule.forEach((item) => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          if (lastVal !== null && item.value !== lastVal && item.value === 1) {
            points.push([d.getTime(), 0.2]); 
          }
          lastVal = item.value;
        }
      });
      return points;
    show:
      datalabels: true
  - entity: sensor.home_schedule
    name: To Green
    type: line
    color: transparent
    stroke_width: 0
    data_generator: |
      let schedule = entity.attributes.schedule;
      if (!schedule) return [];
      let today = new Date(); 
      today.setDate(today.getDate() + 1); 
      today.setHours(0,0,0,0);
      let endToday = new Date(today); 
      endToday.setHours(23,59,59,999);
      let points = [];
      let lastVal = null;
      schedule.sort((a,b) => new Date(a.start) - new Date(b.start));
      schedule.forEach((item) => {
        let d = new Date(item.start);
        if (d >= today && d <= endToday) {
          if (lastVal !== null && item.value !== lastVal && item.value === 0) {
            points.push([d.getTime(), 0.55]); 
          }
          lastVal = item.value;
        }
      });
      return points;
    show:
      datalabels: true
yaxis:
  - show: false
    min: 0
    max: 1
