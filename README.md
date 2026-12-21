<img src="custom_components/xprotect/brand/logo.png" alt="XProtect" width="520">

# XProtect

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=krisrice1990-alt&repository=xprotect&category=integration)
[![Downloads](https://img.shields.io/github/downloads/krisrice1990-alt/xprotect/total.svg)](https://github.com/krisrice1990-alt/xprotect/releases)
<!-- ha-marketplace:exclude-end -->

Home Assistant integration for Milestone XProtect, over the local
API Gateway. No cloud account.

> **Not affiliated with Milestone Systems.** XProtect is a registered
> trademark of Milestone Systems A/S. This is a community integration.

**Status: unproven.** Built against Milestone's documented APIs and
tested offline with mocked payloads. It has not been proven against
a live XProtect system yet. Nothing here is claimed live-proven.
Testing on a real XProtect system is what it needs next.

## What it does

All six XProtect device channel types are discovered: cameras,
microphones, speakers, metadata devices, inputs, and outputs.
Anything your licence tier or XProtect version does not support is
feature-detected and simply does not create entities.

- **Camera** entity per camera with live WebRTC video, and audio
  from the related microphone where the gateway supports it
  (audio needs XProtect 2025 R2+; H.264 cameras only). Still image
  for the camera tile uses the live JPEG task on XProtect 2025 R1+;
  older gateways show no still.
- **Motion**, **Communication**, **Enabled**, and **Recording**
  binary sensors per camera, pushed live over the Event and State
  WebSocket
- **Alarm** binary sensor per camera, on systems with Alarm Manager
  (Express+ and above). Essential+ has no alarms, so no alarm
  entities are created there
- **Communication** and **Enabled** binary sensors for microphones,
  speakers, metadata devices, inputs, and outputs
- **Input** binary sensor per input (activated / deactivated)
- **Output** switch per output (activate / deactivate) plus a
  **Trigger** button (XProtect 2024 R2+)
- **PTZ preset** select per PTZ camera — tap a preset name instead
  of typing it (2024 R2+), plus services for presets and absolute
  pan/tilt/zoom position
- **Button per user-defined event** on the system device — tap to
  trigger it and run its XProtect rules
- System device with **Gateway online**, **Open alarms**, and
  **Last alarm** (name, message, state, priority, time)
- Every device event also fires on the Home Assistant event bus as
  `xprotect_event`, for automations that want the raw event
- Entities go **unavailable** when the connection drops — never a
  fake "no motion"

## Services

- `xprotect.goto_ptz_preset` — move a PTZ camera to a named preset
- `xprotect.set_ptz_absolute_position` /
  `xprotect.get_ptz_absolute_position` — absolute pan/tilt/zoom
- `xprotect.trigger_user_defined_event` — trigger by name or ID
- `xprotect.get_stored_events` — stored events, newest first
- `xprotect.acknowledge_alarm`, `xprotect.close_alarm`,
  `xprotect.update_alarm` — change alarm state/priority by name or ID
- `xprotect.trigger_alarm` — create a new alarm on a camera
- `xprotect.create_bookmark` — bookmark a recording interval
  (Professional+ and above)
- `xprotect.create_evidence_lock` — protect a recording interval
  from deletion (Corporate)

Alarm services need Alarm Manager (Express+ and above). Bookmarks
and evidence locks need XProtect 2024 R2+. If your tier does not
support one, the service fails with a plain message saying so.

## What it does not do

These XProtect Mobile / Smart Client features have no documented
API Gateway path, so they are not built and not faked:

- **Recorded snapshot** — only the live still above; no documented
  recorded-frame endpoint
- **Video push** (phone camera into XProtect) — Mobile Server only
- **Investigations** — Smart Client / Mobile app only
- **Smart Map** — no documented gateway path for the map itself
- **Access doors** (lock/unlock) — no direct gateway command;
  Milestone's documented route is a user-defined event plus an
  XProtect rule that opens the door, which the event buttons above
  can trigger. Door events may also arrive as `xprotect_event`,
  unverified
- **Push-to-talk** to speakers — the gateway WebRTC audio path is
  listen-only from a related microphone; no documented send path
- **Playback in the camera tile** — the gateway supports WebRTC
  playback, but Home Assistant camera entities are live-only;
  there is no playback control surface to drive it from
- No Windows/AD login — a basic user is required (below)
- No video export, no recorded metadata/GPS

## Requirements

- Home Assistant **2024.11.0 or newer**.
- XProtect **2023 R3 or newer** is the design target (Event and State
  WebSocket), but this is **not yet proven on a live system**. The
  integration does not send the websocket `authenticate` command
  (Milestone added that in 2024 R1); it authenticates with the
  Authorization header, then requires acknowledged `startSession` and
  `addSubscription` replies before sensors become available. If your
  gateway rejects that, please report the exact XProtect version.
  The API Gateway must be installed — it is mandatory from 2023 R3,
  and usually runs on the management server host.
- A **basic user** for Home Assistant:
  1. In the Management Client: **Security → Basic users → Add basic
     user**. Name it e.g. `homeassistant`, set a password.
  2. **Security → Roles**: put the user in a role that can see your
     cameras and devices (Administrators works; a narrower role
     with camera/device read access is better). Outputs, alarms,
     bookmarks, and user-defined events also need their role
     permissions if you use them.
- Motion detection enabled on the cameras in XProtect (camera
  **Motion** settings), or hardware motion events from the cameras
  themselves.
- Alarms need Express+ or above (Alarm Manager). PTZ presets,
  outputs, bookmarks, and evidence locks need 2024 R2+. WebRTC
  audio needs 2025 R2+ and an H.264 camera stream.

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (custom repository)

1. In Home Assistant, open **Settings → Marketplace**, then the
   three-dot menu → **Custom repositories**.
2. Add `https://github.com/krisrice1990-alt/xprotect`,
   category **Integration**.
3. Install **XProtect**, then restart Home Assistant.
4. **Settings → Devices & services → Add integration →
   XProtect**.

### Manual

1. In your Home Assistant config folder, create `custom_components`
   if it does not exist yet — that is normal on a fresh install.
2. Copy the whole `xprotect` folder from this repo's
   `custom_components/` into it, so the final path is exactly
   `config/custom_components/xprotect/manifest.json`.
   Do not nest it (`custom_components/xprotect/xprotect/...`) and do
   not copy loose files.
3. Restart Home Assistant, then add the integration as below.
<!-- ha-marketplace:exclude-end -->

## Setup

1. **Settings → Devices & services → Add integration →
   XProtect**.
2. Enter the bare API Gateway host/IP (usually the management
   server; no `https://`, path, or port in the Host field — IPv6 may
   be bare or bracketed), port (443 for HTTPS; your gateway may use
   another port — check the API Gateway install), and the basic
   username/password. The same system cannot be added twice via
   hostname/IP, port, or HTTPS variants.
3. Leave **Use HTTPS** on if your gateway has a certificate.
   **Warning:** turning HTTPS off sends the password and token in
   cleartext on your network. Turning **Verify SSL certificate** off
   (self-signed certificate) removes protection against a fake
   server impersonating your gateway. Only do either on a network
   you trust.
4. Submit. Setup proves cameras are visible, event types include
   Motion Started, and the websocket session/subscription handshake
   works; zero enabled cameras is an error, not an empty entry.
   Your cameras and other devices appear with their sensors,
   switches, buttons, and camera entities.

Options (three-dot menu → **Configure**): device-list refresh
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
`communication_stopped`, `input_activated`, `input_deactivated`,
`output_activated`, `output_deactivated`, `recording_started`,
`recording_stopped`, `alarm`, `other`), `source`
(e.g. `cameras/<id>`), `source_id`, `resource_type`, `time`, `data`.

## Something wrong? Get debug logs in 1 minute

1. **Settings → Devices & services → XProtect**
2. Three-dot menu → **Enable debug logging**
3. Make the problem happen (walk in front of a camera, wait a
   minute or two)
4. Same menu → **Disable debug logging** — Home Assistant offers
   the log file for download
5. Same menu → **Download diagnostics**
6. Attach both files to a GitHub issue

The diagnostics file has your host, username, password and system
IDs removed, including encoded/case variants in error text. It does
include device IDs/names/models — check it before posting.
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
  (Essential+). If instead the alarms endpoint returns a permission
  or server error, diagnostics shows `alarms_supported: null` with
  an `alarms_error`; that is a degraded state to report, not
  Essential+.
- **Camera tile shows no video** — the camera stream must be
  H.264, and WebRTC needs a network path between your browser/app
  and the API Gateway (same LAN, or STUN/TURN configured on the
  gateway). This path is unproven on a live system; a debug log
  with the exact XProtect version is the useful report.
- **Entities unavailable** — the websocket to the gateway dropped
  or its session/subscription was not acknowledged; it reconnects
  with backoff (including after clean closes) and resumes the
  session, replaying missed events where the server still holds
  them. Replayed events are de-duplicated.

## How it connects

Local network only, to your API Gateway: OAuth2 password grant for a
bearer token (basic user), Configuration REST API for device
discovery, PTZ and outputs, Event and State WebSocket for live
events/state, Events and Alarms REST APIs, Bookmarks and Evidence
Locks REST APIs, and WebRTC signaling for live video/audio. Event
types are discovered from your system by name — no hardcoded IDs.
Credentials are stored only in the Home Assistant config entry.

## Support

- Donate: [PayPal](https://paypal.me/ricearoni420)
