<img src="custom_components/xprotect/brand/logo.png" alt="XProtect" width="520">

# XProtect

<!-- ha-marketplace:exclude-start -->
[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=krisrice1990-alt&repository=xprotect&category=integration)
[![Downloads](https://img.shields.io/github/downloads/krisrice1990-alt/xprotect/total.svg)](https://github.com/krisrice1990-alt/xprotect/releases)
[![Support](https://img.shields.io/badge/support-PayPal-00457C?logo=paypal&logoColor=white)](https://paypal.me/ricearoni420)
<!-- ha-marketplace:exclude-end -->

Home Assistant integration for Milestone XProtect, over the local
API Gateway. No cloud account.

> **Not affiliated with Milestone Systems.** XProtect is a registered
> trademark of Milestone Systems A/S. This is a community integration.

**Status: unproven.** Built against Milestone's documented APIs.
Testing so far is offline only: mocked payloads and a fake gateway
in unit tests. That proves request/response handling, not gateway
behaviour. It has not been tested against a real XProtect server
yet, and nothing here is claimed live-proven. Owner testing on a
real XProtect system is what it needs next.

**Supported languages:** English, Spanish, French, German, Italian,
Portuguese, Dutch, Polish, Japanese, and Chinese (Simplified).

## What it does

All six XProtect device channel types are discovered: cameras,
microphones, speakers, metadata devices, inputs, and outputs.
Anything your licence tier or XProtect version does not support is
feature-detected and simply does not create entities.

- **Camera** entity per camera with live WebRTC video, and audio
  from the related microphone where the gateway supports it
  (audio needs XProtect 2025 R2+). Still image for the camera tile
  uses the live JPEG task on XProtect 2025 R1+; older gateways show
  no still. The entity shows the camera's configured stream codecs
  (`configured_codecs`, or `Unknown` when the gateway does not say)
  and, after a stream opens, the codecs in the gateway's WebRTC
  offer (`video_codecs`). Older gateways stream H.264 only; the
  gateway adds MJPEG/H.265 in XProtect 2025 R3, but whether your
  browser/app can play those in Home Assistant is unproven.
- **Playback camera** entity per camera (disabled by default —
  enable it in the entity registry), plus **Playback start**,
  **Playback speed**, and **Playback skip gaps** controls (also
  disabled by default). Set them, then open the playback entity:
  settings apply when the stream opens. An open stream cannot seek
  or change speed — the gateway has no mid-session seek, so close
  and reopen it. Speed must be above 0 and at most 32; audio only
  plays at exactly speed 1. The playback still image is the
  recorded frame at the start time on XProtect 2025 R3+ (recorded
  resolution only); older gateways show no playback still, never a
  live frame dressed up as a past one.
- **Microphone audio** entity per microphone (disabled by default):
  listen-only WebRTC audio from that microphone alone, no camera
  needed (XProtect 2025 R2+).
- **Location attributes** where XProtect has them set (Smart Map
  position): latitude, longitude, coverage direction/field of
  view/depth on camera and device entities. Unset position means
  no attributes — never a made-up location. There is no map.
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
- **PTZ move** buttons per camera (up/down/left/right/zoom in/out/
  home, disabled by default) and continuous-move services, over
  the gateway WebRTC data channel (XProtect 2025 R1+). Continuous
  movement always stops by itself after the set duration (at most
  60 seconds), on the stop service, and when the integration
  unloads. Milestone does not guarantee command ordering, so a
  delayed start could in theory run after a stop; the automatic
  stop bounds that.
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
- `xprotect.set_playback` — set playback start time, speed, and
  skip-gaps for a camera (applies when the playback entity opens)
- `xprotect.ptz_move_start` / `xprotect.ptz_move_stop` —
  continuous PTZ movement with speed and automatic stop
  (2025 R1+)
- `xprotect.ptz_move` — one PTZ step or home (2025 R1+)
- `xprotect.clear_settings_backup` — delete the saved settings
  backup (see Settings backup above)

Alarm services need Alarm Manager (Express+ and above). Bookmarks
and evidence locks need XProtect 2024 R2+. If your tier does not
support one, the service fails with a plain message saying so.

## What it does not do

These XProtect Mobile / Smart Client features have no documented
API Gateway path, so they are not built and not faked:

- **Recording sequences list** — XProtect 2025 R3 adds it to the
  gateway, but Milestone has not documented the endpoint or fields,
  so it is not built rather than guessed
- **Video push** (phone camera into XProtect) — Mobile Server only
- **Investigations** — Smart Client / Mobile app only
- **Smart Map itself** — device positions are shown as attributes
  (above); there is no documented gateway path for the map
- **Access doors** (lock/unlock) — no direct gateway command;
  Milestone's documented route is a user-defined event plus an
  XProtect rule that opens the door, which the event buttons above
  can trigger. Door events may also arrive as `xprotect_event`,
  unverified
- **Push-to-talk** to speakers — the gateway WebRTC audio path is
  listen-only from a related microphone; no documented send path
- **Seeking an open playback stream** — the gateway cannot seek or
  change speed mid-session; close and reopen the playback entity
- **Metadata streams** — metadata devices are discovered with
  communication/enabled state only; no documented gateway stream
- No Windows/AD login — a basic user is required (below)
- No video export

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
  audio and microphone entities need 2025 R2+. PTZ move buttons and
  services need 2025 R1+. The recorded playback still needs
  2025 R3+. MJPEG/H.265 gateway streaming needs 2025 R3+ and a
  browser/app that can play it; older gateways need an H.264
  camera stream.
- PTZ move uses a pinned `aiortc` library (Home Assistant installs
  it automatically) because the move commands travel on a WebRTC
  data channel that Home Assistant must open itself. If that
  install fails, the integration will not load — report it with
  your Home Assistant version.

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

### Settings backup (delete + re-add)

Your settings are saved automatically: host, port, HTTPS settings,
username/password, options, and entity customizations you set in
Home Assistant (name, area, icon, disabled). If you delete the
XProtect entry and add the integration again, setup offers
**Restore saved settings** first — it reconnects with the saved
login, no password to retype. You can also set up a new system
instead. If the saved settings no longer work, you land on the
normal setup form with the saved values filled in to fix.

The backup survives removing the entry on purpose, so removal alone
does not erase your settings. It is stored in Home Assistant's
`.storage` folder, the same place and protection level as Home
Assistant's own config-entry storage, which already holds the
password — nothing extra is written in plaintext. To remove the
backup for good, delete the entry first, then either add the
integration again and choose **Delete saved settings** in the setup
menu (this works even after a restart, when no XProtect entry is
loaded), or run the `xprotect.clear_settings_backup` service
(Developer tools → Actions) while the integration is still loaded.
While an entry is set up, its settings are saved again, so clearing
before deleting will not stick.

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
- **Camera tile shows no video** — check the entity's
  `configured_codecs` attribute: older gateways stream H.264 only,
  and a non-H.264 camera can connect and still show black video.
  Masked cameras cannot be used over WebRTC at all. WebRTC also
  needs a network path between your browser/app and the API
  Gateway (same LAN, or STUN/TURN configured on the gateway);
  gateway ICE servers are passed through to the browser. This path
  is unproven on a live system; a debug log with the exact
  XProtect version is the useful report.
- **Playback shows nothing** — check the start time is inside the
  camera's recording retention, speed is above 0, and remember
  settings only apply when the playback entity is opened. Very old
  start times (more than about 24 days before recordings begin)
  can wrap around on the gateway and show nothing.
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
Locks REST APIs, and WebRTC signaling for live/playback
video/audio and PTZ move commands. Event
types are discovered from your system by name — no hardcoded IDs.
Credentials are stored only in the Home Assistant config entry.
