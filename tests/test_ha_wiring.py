"""HA-shaped wiring tests with stubs (simulated; no live HA/XProtect)."""
import asyncio, enum, importlib.util, pathlib, sys, types, unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "custom_components" / "xprotect"

def mod(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module

class Platform(enum.Enum):
    BINARY_SENSOR = "binary_sensor"
    BUTTON = "button"
    CAMERA = "camera"
    DATETIME = "datetime"
    NUMBER = "number"
    SELECT = "select"
    SENSOR = "sensor"
    SWITCH = "switch"

class ConfigEntry:
    def __init__(self, entry_id="entry1", data=None, options=None, unique_id=None, version=2, title="XProtect"):
        self.entry_id, self.data, self.options = entry_id, data or {}, options or {}
        self.unique_id, self.version, self.title = unique_id, version, title
        self.runtime_data = None
        self._unload = []
    def async_on_unload(self, cb): self._unload.append(cb); return cb
    def add_update_listener(self, cb): return lambda: None

class HomeAssistant: pass
class ServiceCall:
    def __init__(self, data): self.data = data
class HomeAssistantError(Exception): pass
class ConfigEntryError(HomeAssistantError): pass
class ConfigEntryAuthFailed(HomeAssistantError): pass
class UpdateFailed(Exception): pass

class DataUpdateCoordinator:
    def __class_getitem__(cls, item): return cls
    def __init__(self, hass, logger, *, name, update_interval, config_entry=None):
        self.hass, self.name = hass, name
        self.update_interval, self.config_entry = update_interval, config_entry
        self.data, self.last_update_success = None, True
    async def async_config_entry_first_refresh(self):
        self.data = await self._async_update_data()
        self.last_update_success = True

class CoordinatorEntity:
    def __class_getitem__(cls, item): return cls
    def __init__(self, coordinator): self.coordinator = coordinator
    async def async_added_to_hass(self): pass
    def async_on_remove(self, cb): self._remove = cb
    def async_write_ha_state(self): pass

class BinarySensorEntity: pass
class BinarySensorDeviceClass(enum.Enum):
    MOTION = "motion"; CONNECTIVITY = "connectivity"; PROBLEM = "problem"

class FlowResult(dict): pass
class ConfigFlow:
    def __init_subclass__(cls, domain=None, **kw): super().__init_subclass__()
    async def async_set_unique_id(self, unique_id): self.unique_id = unique_id
    def _abort_if_unique_id_configured(self): pass
    def async_create_entry(self, *, title, data): return {"type": "create", "title": title, "data": data}
    def async_abort(self, *, reason): return {"type": "abort", "reason": reason}
    def async_show_form(self, *, step_id, data_schema, errors): return {"type": "form", "step_id": step_id, "errors": errors}
class OptionsFlow:
    def async_create_entry(self, *, title, data): return {"type": "create", "data": data}
    def async_show_form(self, *, step_id, data_schema): return {"type": "form", "step_id": step_id}

def selector_factory(*a, **kw): return object()
class _Selector:
    def __init__(self, *a, **kw): pass
class TextSelectorType(enum.Enum): PASSWORD = "password"
class NumberSelectorMode(enum.Enum): BOX = "box"

# voluptuous stub
vol = mod("voluptuous")
vol.Schema = lambda schema: schema
vol.Required = lambda key, default=None: key
vol.Optional = lambda key, default=None: key
vol.Coerce = lambda typ: typ

ha = mod("homeassistant"); ha.__path__ = []
mod("homeassistant.config_entries", ConfigEntry=ConfigEntry, ConfigFlow=ConfigFlow, OptionsFlow=OptionsFlow)
mod("homeassistant.const", Platform=Platform)
class SupportsResponse(enum.Enum):
    NONE = "none"; OPTIONAL = "optional"; ONLY = "only"
mod("homeassistant.core", HomeAssistant=HomeAssistant, ServiceCall=ServiceCall, callback=lambda f: f,
    SupportsResponse=SupportsResponse)
mod("homeassistant.exceptions", HomeAssistantError=HomeAssistantError,
    ConfigEntryError=ConfigEntryError, ConfigEntryAuthFailed=ConfigEntryAuthFailed)
mod("homeassistant.data_entry_flow", FlowResult=FlowResult)
components = mod("homeassistant.components"); components.__path__ = []
mod("homeassistant.components.binary_sensor",
    BinarySensorDeviceClass=BinarySensorDeviceClass, BinarySensorEntity=BinarySensorEntity)
helpers = mod("homeassistant.helpers"); helpers.__path__ = []
mod("homeassistant.helpers.config_validation", string=str, datetime=lambda v: v, boolean=bool)
mod("homeassistant.helpers.aiohttp_client", async_get_clientsession=lambda hass: hass.session)
mod("homeassistant.helpers.device_registry", async_get=lambda hass: hass.device_registry,
    DeviceInfo=dict)
mod("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.entity_registry)
mod("homeassistant.helpers.entity_platform", AddEntitiesCallback=object)
mod("homeassistant.helpers.update_coordinator",
    DataUpdateCoordinator=DataUpdateCoordinator, UpdateFailed=UpdateFailed,
    CoordinatorEntity=CoordinatorEntity)
mod("homeassistant.helpers.selector", BooleanSelector=_Selector, NumberSelector=_Selector,
    NumberSelectorConfig=_Selector, NumberSelectorMode=NumberSelectorMode,
    TextSelector=_Selector, TextSelectorConfig=_Selector, TextSelectorType=TextSelectorType)
# __init__ imports helpers as package attrs too
helpers.config_validation = sys.modules["homeassistant.helpers.config_validation"]
helpers.device_registry = sys.modules["homeassistant.helpers.device_registry"]
helpers.entity_registry = sys.modules["homeassistant.helpers.entity_registry"]

pkg = types.ModuleType("xprotect_pkg"); pkg.__path__ = [str(PKG_DIR)]
sys.modules["xprotect_pkg"] = pkg
def load_pkg(name):
    spec = importlib.util.spec_from_file_location(f"xprotect_pkg.{name}", PKG_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

const = load_pkg("const"); protocol = load_pkg("protocol"); api = load_pkg("api")
coordinator_mod = load_pkg("coordinator"); binary = load_pkg("binary_sensor")
config_flow = load_pkg("config_flow"); integration = load_pkg("__init__")
load_pkg("diagnostics")

class FakeBus:
    def __init__(self): self.events = []
    def async_fire(self, event_type, payload): self.events.append((event_type, payload))

class FakeConfigEntries:
    def __init__(self, entries=None):
        self.entries = entries or []
        self.updates, self.reloads = [], []
    def async_entries(self, domain): return list(self.entries)
    def async_get_entry(self, entry_id):
        return next((e for e in self.entries if e.entry_id == entry_id), None)
    def async_update_entry(self, entry, **kw):
        self.updates.append((entry.entry_id, kw))
        if "data" in kw: entry.data = kw["data"]
        if "unique_id" in kw: entry.unique_id = kw["unique_id"]
        if "version" in kw: entry.version = kw["version"]
    async def async_forward_entry_setups(self, entry, platforms): pass
    async def async_unload_platforms(self, entry, platforms): return True
    async def async_reload(self, entry_id): self.reloads.append(entry_id)
    def async_schedule_reload(self, entry_id): self.reloads.append(entry_id)

class FakeServices:
    def __init__(self): self.handlers = {}
    def has_service(self, domain, service): return (domain, service) in self.handlers
    def async_register(self, domain, service, handler, schema=None, supports_response=None):
        self.handlers[(domain, service)] = handler
    def async_remove(self, domain, service): self.handlers.pop((domain, service), None)

class FakeHass:
    def __init__(self, entries=None):
        self.data, self.bus, self.session = {}, FakeBus(), object()
        self.config_entries = FakeConfigEntries(entries)
        self.services = FakeServices()
        self.loop = types.SimpleNamespace(call_later=lambda delay, cb: types.SimpleNamespace(cancel=lambda: None))
        self.entity_registry = types.SimpleNamespace(entities={})
        self.device_registry = types.SimpleNamespace(devices={})
    def async_create_background_task(self, coro, name):
        return asyncio.get_running_loop().create_task(coro)

def make_entry(**kw):
    data = {"host": "192.168.1.10", "port": 443, "username": "hauser",
            "password": "secretpw", "use_ssl": True, "verify_ssl": True,
            "system_id": "site:site-1", "site_id": "site-1"}
    data.update(kw.pop("data", {}))
    return ConfigEntry(data=data, unique_id="site:site-1", **kw)

class FakeClient:
    host = "192.168.1.10"; secrets = [host, "hauser", "secretpw"]
    use_ssl = verify_ssl = True; ssl_option = True
    ws_url = "wss://192.168.1.10:443/api/ws/events/v1"
    last_alarm_error = None
    def __init__(self):
        self.cameras = [protocol.Camera("cam-1", "Front", True)]
        self.alarm_result = (True, {})
        self.auth_error = False
    async def async_cameras(self):
        if self.auth_error: raise api.XProtectAuthError("bad login")
        return list(self.cameras)
    async def async_event_types(self):
        return {"et1": {"name": "Motion Started", "kind": "motion_started"}}
    async def async_alarm_counts(self):
        supported, counts = self.alarm_result
        self.last_alarm_error = "alarms endpoint returned HTTP 403" if supported is None else None
        return supported, counts
    async def async_devices(self, resource):
        return True, []
    async def async_named_collection(self, resource):
        return True, []
    async def async_user_defined_events(self):
        return True, []
    async def async_ptz_presets(self, camera_id):
        raise api.XProtectGatewayError("no PTZ")
    async def async_alarms(self):
        supported, counts = self.alarm_result
        self.last_alarm_error = "alarms endpoint returned HTTP 403" if supported is None else None
        alarms = [{"id": f"a{i}", "state": "new", "source_id": cam}
                  for cam, n in counts.items() for i in range(n)]
        return supported, alarms
    async def async_token(self, force=False): return "tok"

def make_coordinator(hass=None, entry=None, client=None, session=None):
    hass = hass or FakeHass(); entry = entry or make_entry(); client = client or FakeClient()
    return coordinator_mod.XProtectCoordinator(
        hass, entry, client, session or object(),
        scan_interval=300, motion_off_delay=30)

class TestCoordinatorWiring(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_poll_publishes_before_notify_and_alarm_degraded(self):
        coord = make_coordinator()
        coord.client.alarm_result = (None, {})
        seen = []
        coord.add_listener(lambda: seen.append(list((coord.data or {}).keys())))
        result = self.run_async(coord._async_update_data())
        self.assertEqual(seen, [["cam-1"]])  # listener saw new data same poll
        self.assertEqual(list(result), ["cam-1"])
        self.assertIsNone(coord.alarms_supported)
        self.assertEqual(coord.degraded, ["alarms_error"])
        self.assertEqual(coord.config_entry, coord.entry)
    def test_auth_failure_triggers_reauth_type(self):
        coord = make_coordinator(); coord.client.auth_error = True
        with self.assertRaises(ConfigEntryAuthFailed):
            self.run_async(coord._async_update_data())
    def test_event_dedupe_and_command_error(self):
        hass = FakeHass(); coord = make_coordinator(hass=hass)
        coord.event_types = {"et1": {"name": "Motion Started", "kind": "motion_started"}}
        payload = {"events": [{"type": "et1", "source": "cameras/cam-1", "id": "5"}]}
        coord._handle_message(payload); coord._handle_message(payload)
        self.assertEqual(len(hass.bus.events), 1)
        with self.assertRaises(api.XProtectGatewayError):
            coord._handle_message({"commandId": 3, "status": 403})

class TestBinaryWiring(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_dynamic_alarm_and_stable_unique_id(self):
        entry = make_entry(); coord = make_coordinator(entry=entry)
        entry.runtime_data = coord
        coord.data = {"cam-1": protocol.Camera("cam-1", "Front", True)}
        coord.alarms_supported = False
        added = []
        self.run_async(binary.async_setup_entry(FakeHass(), entry, added.extend))
        self.assertEqual(len(added), 5)
        cam_entities = [e for e in added if "_cam-1_" in e._attr_unique_id]
        self.assertEqual(len(cam_entities), 4)
        self.assertTrue(all(e._attr_unique_id.startswith("site:site-1_cam-1_") for e in cam_entities))
        coord.alarms_supported = True
        coord._notify()
        self.assertEqual(len(added), 6)
        alarm = added[-1]
        self.assertTrue(alarm.available)
        coord.alarms_supported = None; coord.alarms_error = "HTTP 403"
        self.assertFalse(alarm.available)

class TestConfigFlowWiring(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def flow(self, hass):
        flow = config_flow.XProtectConfigFlow()
        flow.hass, flow.context = hass, {}
        return flow
    def test_duplicate_before_validate(self):
        existing = make_entry()
        hass = FakeHass([existing]); flow = self.flow(hass)
        calls = []
        async def validate(data): calls.append(data); return {}
        flow._async_validate = validate
        result = self.run_async(flow.async_step_user({
            "host": "192.168.1.10", "port": 8443, "username": "u",
            "password": "pw", "use_ssl": False, "verify_ssl": False}))
        self.assertEqual(result, {"type": "abort", "reason": "already_configured"})
        self.assertEqual(calls, [])
    def test_reconfigure_wrong_system_and_duplicate(self):
        entry = make_entry(); other = make_entry(entry_id="entry2", data={"host": "192.168.1.11", "system_id": "site:site-2", "site_id": "site-2"})
        hass = FakeHass([entry, other]); flow = self.flow(hass)
        flow.context = {"entry_id": "entry1"}
        async def validate(data):
            return {"site_id": "site-2", "system_id": "site:site-2"}
        flow._async_validate = validate
        result = self.run_async(flow.async_step_reconfigure({
            "host": "192.168.1.12", "port": 443, "username": "u",
            "password": "pw", "use_ssl": True, "verify_ssl": True}))
        self.assertEqual(result["errors"], {"base": "wrong_system"})
    def test_reauth_credentials_only_single_update(self):
        entry = make_entry(); entry.state = "loaded"; hass = FakeHass([entry]); flow = self.flow(hass)
        flow.context = {"entry_id": "entry1"}
        seen = {}
        async def validate(data):
            seen.update(data)
            return {"site_id": "site-1", "system_id": "site:site-1"}
        flow._async_validate = validate
        self.run_async(flow.async_step_reauth(entry.data))
        result = self.run_async(flow.async_step_reauth_confirm(
            {"username": "newuser", "password": "newpw"}))
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(seen["host"], "192.168.1.10")
        self.assertEqual(len(hass.config_entries.updates), 1)
        self.assertEqual(hass.config_entries.reloads, [])

    def test_reauth_failed_setup_reloads(self):
        entry = make_entry(); entry.state = "setup_retry"
        hass = FakeHass([entry]); flow = self.flow(hass)
        flow.context = {"entry_id": "entry1"}
        async def validate(data):
            return {"site_id": "site-1", "system_id": "site:site-1"}
        flow._async_validate = validate
        self.run_async(flow.async_step_reauth(entry.data))
        result = self.run_async(flow.async_step_reauth_confirm(
            {"username": "u", "password": "pw"}))
        self.assertEqual(result["reason"], "reauth_successful")
        self.assertEqual(hass.config_entries.reloads, ["entry1"])

class TestInitWiring(unittest.TestCase):
    def run_async(self, coro): return asyncio.run(coro)
    def test_migration_and_registry(self):
        entry = ConfigEntry(entry_id="oldentry", version=1, unique_id="SITE-1",
                            data={"host": "EXAMPLE.com.", "port": 443,
                                  "username": "u", "password": "pw"})
        hass = FakeHass([entry])
        self.assertTrue(self.run_async(integration.async_migrate_entry(hass, entry)))
        self.assertEqual(entry.version, 2)
        self.assertEqual(entry.unique_id, "site:site-1")
        self.assertEqual(entry.data["host"], "example.com")
        reg = types.SimpleNamespace(entity_id="binary_sensor.front_motion",
            config_entry_id="oldentry", unique_id="oldentry_cam-1_motion")
        hass.entity_registry.entities = {"binary_sensor.front_motion": reg}
        hass.entity_registry.async_update_entity = lambda eid, new_unique_id: setattr(reg, "unique_id", new_unique_id)
        device = types.SimpleNamespace(id="dev1", config_entries={"oldentry"},
            identifiers={("xprotect", "oldentry_cam-1")})
        hass.device_registry.devices = {"dev1": device}
        hass.device_registry.async_update_device = lambda did, new_identifiers: setattr(device, "identifiers", new_identifiers)
        integration._migrate_registries(hass, entry, "site:site-1")
        self.assertEqual(reg.unique_id, "site:site-1_cam-1_motion")
        self.assertEqual(device.identifiers, {("xprotect", "site:site-1_cam-1")})
    def test_service_ambiguous_and_cleanup(self):
        entries = []
        for idx in (1, 2):
            entry = make_entry(entry_id=f"entry{idx}")
            coord = make_coordinator(entry=entry)
            coord.data = {"cam-1": protocol.Camera("cam-1", "Front", True)}
            entry.runtime_data = coord
            entries.append(entry)
        hass = FakeHass(entries)
        integration._async_register_services(hass)
        handler = hass.services.handlers[("xprotect", "goto_ptz_preset")]
        with self.assertRaises(HomeAssistantError):
            self.run_async(handler(ServiceCall({"camera_id": "cam-1", "preset": "Home"})))
        async def stop(): pass
        for entry in entries: entry.runtime_data.async_stop = stop
        self.run_async(integration.async_unload_entry(hass, entries[0]))
        self.assertIn(("xprotect", "goto_ptz_preset"), hass.services.handlers)
        self.run_async(integration.async_unload_entry(hass, entries[1]))
        self.assertNotIn(("xprotect", "goto_ptz_preset"), hass.services.handlers)

if __name__ == "__main__":
    unittest.main()
