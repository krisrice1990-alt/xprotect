# XProtect Connect

Home Assistant integration for Milestone XProtect: camera motion,
communication status, alarms, and live events from your XProtect
system, over the local API Gateway. No cloud account.

> **Not affiliated with Milestone Systems.** XProtect is a registered
> trademark of Milestone Systems A/S. This is a community integration.

**Beta:** built against Milestone's documented APIs and tested
offline with mocked payloads. It has not yet been proven against a
live XProtect system — if you run one, a test report (good or bad)
on the issue tracker is the most useful thing you can send.

## What it does

- One device per XProtect camera
- **Motion** binary sensor per camera (Motion Started / Stopped,
  including hardware motion), pushed live over the Event and State
  WebSocket — use it as an automation trigger
- **Communication** binary sensor per camera (online / lost)
- **Alarm** binary sensor per camera, on systems with Alarm Manager
  (Express+ and above). Essential+ has no alarms, so no alarm
  entities are created there
- Every camera event also fires on the Home Assistant event bus as
  `xprotect_event`, for automations that want the raw event
- **PTZ preset service** (`xprotect.goto_ptz_preset`) on
  XProtect 2024 R2+
- Entities go **unavailable** when the connection drops — never a
  fake "no motion"

## What it does not do (v1)

- **No camera picture.** No live stream, no snapshot, no playback.
  XProtect's documented APIs don't offer a clean stream/snapshot
  path into Home Assistant (no RTSP or JPEG out of the management
  server). If you want video tiles, add the cameras directly by
  RTSP/ONVIF alongside this integration; use this one for the
  events, motion and alarms that only XProtect knows about.
- No Windows/AD login — a basic user is required (below)
- No bookmarks, evidence locks, or alarm acknowledge

## Requirements

- XProtect **2023 R3 or newer** recommended (Event and State
  WebSocket). The API Gateway must be installed — it is mandatory
  from 2023 R3, and usually runs on the management server host.
- A **basic user** for Home Assistant:
  1. In the Management Client: **Security → Basic users → Add basic
     user**. Name it e.g. `homeassistant`, set a password.
  2. **Security → Roles**: put the user in a role that can see your
     cameras and devices (Administrators works; a narrower role
     with camera/device read access is better).
- Motion detection enabled on the cameras in XProtect (camera
  **Motion** settings), or hardware motion events from the cameras
  themselves.
- Alarms need Express+ or above (Alarm Manager). PTZ presets need
  2024 R2+.

## Installation

### Marketplace (custom repository)

1. In Home Assistant, open **Settings → Marketplace**, then the
   three-dot menu → **Custom repositories**.
   (On Home Assistant older than 2026.11 this is HACS.)
2. Add this repository's URL, category **Integration**.
3. Install **XProtect Connect**, then restart Home Assistant.

### Manual

Copy `custom_components/xprotect/` into your Home Assistant
`config/custom_components/` folder and restart Home Assistant.

## Setup

1. **Settings → Devices & services → Add integration →
   XProtect Connect**.
2. Enter the API Gateway host/IP (usually the management server),
   port (443 for HTTPS; your gateway may use another port — check
   the API Gateway install), and the basic username/password.
3. Leave **Use HTTPS** on if your gateway has a certificate. Turn
   **Verify SSL certificate** off only if you use a self-signed
   certificate and understand the trade-off. If your gateway is
   HTTP-only, turn HTTPS off.
4. Submit. Your cameras appear as devices with Motion and
   Communication sensors (plus Alarm where supported).

Options (three-dot menu → **Configure**): camera-list refresh
interval, and the motion off-delay used when XProtect sends Motion
Started but no Motion Stopped (default 30 s; a real Motion Stopped
always turns it off immediately).

## Automation example: motion trigger

```yaml
automation:
  - alias: Front door motion
    trigger:
      - platform: state
        entity_id: binary_sensor.front_door_motion
        to: "on"
    action:
      - service: notify.mobile_app_your_phone
        data:
          message: "Motion at the front door"
```

Or listen for every XProtect event, including ones with no entity:

```yaml
automation:
  - alias: Any XProtect event
    trigger:
      - platform: event
        event_type: xprotect_event
    action:
      - service: logbook.log
        data:
          name: XProtect
          message: >
            {{ trigger.event.data.event_type_name }}
            from {{ trigger.event.data.source }}
```

`xprotect_event` data: `config_entry_id`, `event_id`,
`event_type_id`, `event_type_name`, `kind` (`motion_started`,
`motion_stopped`, `communication_started`, `communication_error`,
`communication_stopped`, `alarm`, `other`), `source`
(e.g. `cameras/<id>`), `source_id`, `resource_type`, `time`, `data`.

## PTZ presets

Developer tools → Actions → **XProtect Connect: Go to PTZ preset**,
with the camera's XProtect ID and the preset name (or ID) as defined
in XProtect. Needs XProtect 2024 R2+ and a PTZ camera.

## Something wrong? Get debug logs in 1 minute

1. **Settings → Devices & services → XProtect Connect**
2. Three-dot menu → **Enable debug logging**
3. Make the problem happen (walk in front of a camera, wait a
   minute or two)
4. Same menu → **Disable debug logging** — Home Assistant offers
   the log file for download
5. Same menu → **Download diagnostics**
6. Attach both files to a GitHub issue

The diagnostics file has your host, username and password removed.
The debug log may contain your server's local address — check it
before posting. It never contains your password or token.

<details>
<summary>Fallback: manual logger config (only if the integration won't load at all)</summary>

```yaml
logger:
  default: warning
  logs:
    custom_components.xprotect: debug
```

</details>

## Troubleshooting

- **"Login rejected"** — the basic user/password is wrong, or you
  used a Windows/AD account. Create a basic user (above).
- **"API Gateway did not answer"** — gateway not installed, wrong
  port, or the user's role can't see cameras. XProtect 2023 R3+
  includes the gateway; older versions need it installed separately.
- **Motion never turns on** — motion detection must be enabled for
  the camera in XProtect, and the camera must be recording/streaming
  for VMD to run. Check the debug log for `Event kind=` lines while
  you walk in front of the camera.
- **No Alarm entities** — your licence tier has no Alarm Manager
  (Essential+), or the alarms API is unavailable. This is detected
  automatically.
- **Entities unavailable** — the websocket to the gateway dropped;
  it reconnects with backoff and resumes the session, replaying
  missed events where the server still holds them.

## How it connects

Local network only, to your API Gateway: OAuth2 password grant for a
bearer token (basic user), Configuration REST API for the camera
list and event-type discovery, Event and State WebSocket for live
events/state, Alarms REST API for active alarms, Configuration REST
tasks for PTZ presets. Event types are discovered from your system
by name — no hardcoded IDs. Credentials are stored only in the
Home Assistant config entry.
