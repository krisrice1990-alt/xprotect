"""Settings backup/restore tests (stubbed HA; no live HA/XProtect)."""
import asyncio
import enum
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "custom_components" / "xprotect"

_TOUCHED = [
    "voluptuous", "homeassistant", "homeassistant.config_entries",
    "homeassistant.core", "homeassistant.data_entry_flow",
    "homeassistant.helpers", "homeassistant.helpers.aiohttp_client",
    "homeassistant.helpers.selector",
]
_SAVED = {name: sys.modules.get(name) for name in _TOUCHED}


def _mod(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


class _Selector:
    def __init__(self, *a, **kw):
        self.args, self.kwargs = a, kw


class _TextType(enum.Enum):
    PASSWORD = "password"


class _Mode(enum.Enum):
    BOX = "box"
    DROPDOWN = "dropdown"


class ConfigFlow:
    def __init_subclass__(cls, domain=None, **kw):
        super().__init_subclass__()

    async def async_set_unique_id(self, unique_id):
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self):
        pass

    def async_create_entry(self, *, title, data, options=None):
        return {"type": "create", "title": title, "data": data, "options": options}

    def async_abort(self, *, reason):
        return {"type": "abort", "reason": reason}

    def async_show_form(self, *, step_id, data_schema, errors):
        return {"type": "form", "step_id": step_id, "errors": errors,
                "schema": data_schema}

    def async_show_menu(self, *, step_id, menu_options):
        return {"type": "menu", "step_id": step_id, "menu_options": menu_options}


class OptionsFlow:
    pass


vol = _mod("voluptuous")
vol.Schema = lambda schema: schema
vol.Required = lambda key, default=None: key
vol.Optional = lambda key, default=None: key
ha = _mod("homeassistant"); ha.__path__ = []
_mod("homeassistant.config_entries", ConfigFlow=ConfigFlow, OptionsFlow=OptionsFlow)
_mod("homeassistant.core", callback=lambda f: f)
_mod("homeassistant.data_entry_flow", FlowResult=dict)
helpers = _mod("homeassistant.helpers"); helpers.__path__ = []
_mod("homeassistant.helpers.aiohttp_client",
     async_get_clientsession=lambda hass: hass.session)
_mod("homeassistant.helpers.selector",
     BooleanSelector=_Selector, NumberSelector=_Selector,
     NumberSelectorConfig=_Selector, NumberSelectorMode=_Mode,
     SelectSelector=_Selector, SelectSelectorConfig=_Selector,
     SelectSelectorMode=_Mode, TextSelector=_Selector,
     TextSelectorConfig=_Selector, TextSelectorType=_TextType)

pkg = types.ModuleType("xprotect_backup_pkg")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["xprotect_backup_pkg"] = pkg


def _load(name):
    spec = importlib.util.spec_from_file_location(
        f"xprotect_backup_pkg.{name}", PKG_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


const = _load("const")
protocol = _load("protocol")
backup = _load("backup")
_load("api")
config_flow = _load("config_flow")

# Restore whatever stub state existed before (other test modules
# install their own stubs when they load).
for _name, _orig in _SAVED.items():
    if _orig is None:
        sys.modules.pop(_name, None)
    else:
        sys.modules[_name] = _orig


class FakeStore:
    def __init__(self):
        self.data = None
        self.removed = False

    async def async_load(self):
        return self.data

    async def async_save(self, data):
        self.data = data

    async def async_remove(self):
        self.data = None
        self.removed = True


class FakeHass:
    def __init__(self, entries=None):
        self.data = {backup._HASS_DATA_KEY: FakeStore()}
        self.session = object()
        self._entries = entries or []
        self.config_entries = types.SimpleNamespace(
            async_entries=lambda domain: list(self._entries))


def make_data(**kw):
    data = {"host": "192.168.1.10", "port": 443, "username": "hauser",
            "password": "secretpw", "use_ssl": True, "verify_ssl": True,
            "system_id": "site:site-1", "site_id": "site-1"}
    data.update(kw)
    return data


class TestSnapshotShape(unittest.TestCase):
    def test_keying_system_and_host(self):
        self.assertEqual(backup.snapshot_key(make_data()), "system:site:site-1")
        no_system = make_data()
        del no_system["system_id"]
        self.assertEqual(
            backup.snapshot_key(no_system), "host:192.168.1.10|hauser")

    def test_multi_server_no_clobber_and_cap(self):
        snapshots = {}
        for idx in range(backup.MAX_SNAPSHOTS + 3):
            snap = backup.make_snapshot(
                data=make_data(host=f"10.0.0.{idx}",
                               system_id=f"site:site-{idx}"),
                options={"scan_interval": 120}, title=f"X{idx}",
                saved_at=float(idx))
            snapshots = backup.merge_snapshot(snapshots, snap)
        self.assertEqual(len(snapshots), backup.MAX_SNAPSHOTS)
        self.assertNotIn("system:site:site-0", snapshots)  # oldest pruned
        self.assertIn(f"system:site:site-{backup.MAX_SNAPSHOTS + 2}", snapshots)
        # Same system replaces, does not add.
        snap = backup.make_snapshot(
            data=make_data(host="10.0.0.99",
                           system_id=f"site:site-{backup.MAX_SNAPSHOTS + 2}"),
            options={}, title="new", saved_at=999.0)
        merged = backup.merge_snapshot(snapshots, snap)
        self.assertEqual(len(merged), backup.MAX_SNAPSHOTS)
        self.assertEqual(
            merged[f"system:site:site-{backup.MAX_SNAPSHOTS + 2}"]["title"],
            "new")

    def test_save_load_clear_roundtrip(self):
        hass = FakeHass()
        snap = backup.make_snapshot(
            data=make_data(), options={"motion_off_delay": 45},
            title="XProtect (192.168.1.10)",
            entity_customizations={"site:site-1_cam_motion": {"name": "Yard"}})

        async def run():
            await backup.async_save_snapshot(hass, snap)
            loaded = await backup.async_load_snapshots(hass)
            self.assertEqual(
                loaded["system:site:site-1"]["data"]["password"], "secretpw")
            self.assertEqual(
                loaded["system:site:site-1"]["options"],
                {"motion_off_delay": 45})
            await backup.async_clear_snapshots(hass)
            self.assertEqual(await backup.async_load_snapshots(hass), {})
            self.assertTrue(hass.data[backup._HASS_DATA_KEY].removed)

        asyncio.run(run())

    def test_corrupt_backup_ignored(self):
        hass = FakeHass()
        hass.data[backup._HASS_DATA_KEY].data = {"snapshots": {"x": "junk"}}

        async def run():
            self.assertEqual(await backup.async_load_snapshots(hass), {})

        asyncio.run(run())


class TestEntityCustomizations(unittest.TestCase):
    def _registry(self):
        entries = {
            "camera.front": types.SimpleNamespace(
                entity_id="camera.front", config_entry_id="e1",
                unique_id="site:site-1_cam_camera", name="Front door",
                area_id="area1", disabled_by=None, icon="mdi:door"),
            "sensor.other": types.SimpleNamespace(
                entity_id="sensor.other", config_entry_id="e2",
                unique_id="site:site-2_x", name="Other",
                area_id=None, disabled_by=None, icon=None),
            "binary_sensor.motion": types.SimpleNamespace(
                entity_id="binary_sensor.motion", config_entry_id="e1",
                unique_id="site:site-1_cam_motion", name=None,
                area_id=None, disabled_by=types.SimpleNamespace(value="user"),
                icon=None),
        }
        registry = types.SimpleNamespace(entities=entries)
        registry.updates = []

        def update(entity_id, **changes):
            registry.updates.append((entity_id, changes))
            for field, value in changes.items():
                setattr(entries[entity_id], field, value)

        registry.async_update_entity = update
        return registry

    def test_collect_only_own_customized(self):
        registry = self._registry()
        found = backup.collect_entity_customizations(registry, "e1")
        self.assertEqual(found, {
            "site:site-1_cam_camera": {
                "name": "Front door", "area_id": "area1", "icon": "mdi:door"},
            "site:site-1_cam_motion": {"disabled_by": "user"},
        })

    def test_apply_never_overwrites_current(self):
        registry = self._registry()
        # Simulate fresh re-add: same unique_ids, new entry id, one
        # entity already renamed after restore.
        for entry in registry.entities.values():
            if entry.config_entry_id == "e1":
                entry.config_entry_id = "e9"
                entry.area_id = None
                entry.icon = None
                entry.disabled_by = None
        registry.entities["camera.front"].name = "Renamed after restore"
        saved = {
            "site:site-1_cam_camera": {
                "name": "Front door", "area_id": "area1", "icon": "mdi:door"},
            "site:site-1_cam_motion": {"disabled_by": "user"},
        }
        updated = backup.apply_entity_customizations(registry, "e9", saved)
        self.assertEqual(updated, 2)
        front = registry.entities["camera.front"]
        self.assertEqual(front.name, "Renamed after restore")  # not overwritten
        self.assertEqual(front.area_id, "area1")
        self.assertEqual(front.icon, "mdi:door")
        self.assertEqual(
            registry.entities["binary_sensor.motion"].disabled_by, "user")


class TestRestoreFlow(unittest.TestCase):
    def _flow(self, hass):
        flow = config_flow.XProtectConfigFlow()
        flow.hass, flow.context = hass, {}
        return flow

    def _seed(self, hass):
        snap = backup.make_snapshot(
            data=make_data(), options={"scan_interval": 120},
            title="XProtect (192.168.1.10)")
        asyncio.run(backup.async_save_snapshot(hass, snap))
        return backup.snapshot_key(make_data())

    def test_menu_offered_and_restore_creates_entry(self):
        hass = FakeHass()
        key = self._seed(hass)
        flow = self._flow(hass)

        async def validate(data):
            self.assertEqual(data["password"], "secretpw")
            return {"site_id": "site-1", "system_id": "site:site-1"}

        flow._async_validate = validate

        async def run():
            menu = await flow.async_step_user()
            self.assertEqual(menu["type"], "menu")
            self.assertEqual(menu["menu_options"],
                             ["restore", "user_new", "delete_saved"])
            form = await flow.async_step_restore()
            self.assertEqual(form["step_id"], "restore")
            result = await flow.async_step_restore({"restore_choice": key})
            self.assertEqual(result["type"], "create")
            self.assertEqual(result["title"], "XProtect (192.168.1.10)")
            self.assertEqual(result["options"], {"scan_interval": 120})
            self.assertEqual(result["data"]["host"], "192.168.1.10")

        asyncio.run(run())

    def test_restore_failure_falls_through_to_manual_form(self):
        hass = FakeHass()
        key = self._seed(hass)
        flow = self._flow(hass)

        async def validate(data):
            raise config_flow.XProtectAuthError("bad login")

        flow._async_validate = validate

        async def run():
            await flow.async_step_user()
            result = await flow.async_step_restore({"restore_choice": key})
            self.assertEqual(result["type"], "form")
            self.assertEqual(result["step_id"], "user")
            self.assertEqual(result["errors"], {"base": "invalid_auth"})

        asyncio.run(run())

    def test_no_backup_no_menu_and_configured_not_offered(self):
        hass = FakeHass()
        flow = self._flow(hass)

        async def run():
            result = await flow.async_step_user()
            self.assertEqual(result["step_id"], "user")

        asyncio.run(run())

        existing = types.SimpleNamespace(
            entry_id="e1", data=make_data(), unique_id="site:site-1")
        hass2 = FakeHass([existing])
        self._seed(hass2)
        flow2 = self._flow(hass2)

        async def run2():
            result = await flow2.async_step_user()
            self.assertEqual(result["step_id"], "user")  # already configured

        asyncio.run(run2())


class TestAuditFixes(unittest.TestCase):
    def _flow(self, hass):
        flow = config_flow.XProtectConfigFlow()
        flow.hass, flow.context = hass, {}
        return flow

    def _seed(self, hass):
        snap = backup.make_snapshot(
            data=make_data(), options={"scan_interval": 120},
            title="XProtect (192.168.1.10)")
        asyncio.run(backup.async_save_snapshot(hass, snap))
        return backup.snapshot_key(make_data())

    def test_delete_saved_from_menu_clears_backup(self):
        hass = FakeHass()
        self._seed(hass)
        flow = self._flow(hass)

        async def run():
            menu = await flow.async_step_user()
            self.assertIn("delete_saved", menu["menu_options"])
            confirm = await flow.async_step_delete_saved()
            self.assertEqual(confirm["step_id"], "delete_saved")
            # Not cleared until confirmed.
            self.assertNotEqual(await backup.async_load_snapshots(hass), {})
            result = await flow.async_step_delete_saved({})
            self.assertEqual(result["step_id"], "user")
            self.assertEqual(await backup.async_load_snapshots(hass), {})
            self.assertTrue(hass.data[backup._HASS_DATA_KEY].removed)

        asyncio.run(run())

    def test_restore_wrong_system_not_created_snapshot_kept(self):
        hass = FakeHass()
        key = self._seed(hass)
        flow = self._flow(hass)

        async def validate(data):
            return {"site_id": "other-site", "system_id": "site:other-site"}

        flow._async_validate = validate

        async def run():
            await flow.async_step_user()
            result = await flow.async_step_restore({"restore_choice": key})
            self.assertEqual(result["type"], "form")
            self.assertEqual(result["step_id"], "user")
            self.assertEqual(
                result["errors"], {"base": "restore_wrong_system"})
            # Snapshot kept for explicit delete / original system.
            self.assertIn(key, await backup.async_load_snapshots(hass))
            # Reservation released: manual setup of the answering
            # system at the same host is not blocked as duplicate.
            manual = await flow.async_step_user(make_data())
            self.assertEqual(manual["type"], "create")
            self.assertEqual(manual["options"], None)

        asyncio.run(run())

    def test_concurrent_saves_do_not_clobber(self):
        import copy

        class SlowStore(FakeStore):
            async def async_load(self):
                await asyncio.sleep(0.01)
                return copy.deepcopy(self.data)

            async def async_save(self, data):
                await asyncio.sleep(0.01)
                self.data = data

        hass = FakeHass()
        hass.data[backup._HASS_DATA_KEY] = SlowStore()
        snap_a = backup.make_snapshot(
            data=make_data(), options={}, title="A")
        snap_b = backup.make_snapshot(
            data=make_data(host="192.168.1.11", system_id="site:site-2",
                           site_id="site-2"),
            options={}, title="B")

        async def run():
            await asyncio.gather(
                backup.async_save_snapshot(hass, snap_a),
                backup.async_save_snapshot(hass, snap_b),
            )
            loaded = await backup.async_load_snapshots(hass)
            self.assertEqual(
                set(loaded), {"system:site:site-1", "system:site:site-2"})

        asyncio.run(run())

    def test_customizations_union_on_resave(self):
        hass = FakeHass()
        first = backup.make_snapshot(
            data=make_data(), options={}, title="X",
            entity_customizations={
                "uid_cam": {"name": "Yard", "area_id": "area1"},
                "uid_gone": {"name": "Old sensor"},
            })
        # Setup-time snapshot: only uid_cam registered now, renamed.
        second = backup.make_snapshot(
            data=make_data(), options={}, title="X",
            entity_customizations={"uid_cam": {"name": "Back yard"}})

        async def run():
            await backup.async_save_snapshot(hass, first)
            await backup.async_save_snapshot(hass, second)
            loaded = await backup.async_load_snapshots(hass)
            custom = loaded["system:site:site-1"]["entity_customizations"]
            self.assertEqual(custom["uid_cam"],
                             {"name": "Back yard", "area_id": "area1"})
            self.assertEqual(custom["uid_gone"], {"name": "Old sensor"})

        asyncio.run(run())

    def test_unreadable_or_corrupt_backup_not_overwritten(self):
        class BrokenStore(FakeStore):
            async def async_load(self):
                raise OSError("disk gone")

        hass = FakeHass()
        store = BrokenStore()
        store.data = {"snapshots": {"keep": "me"}}
        hass.data[backup._HASS_DATA_KEY] = store
        snap = backup.make_snapshot(data=make_data(), options={}, title="X")
        with self.assertRaises(RuntimeError):
            asyncio.run(backup.async_save_snapshot(hass, snap))
        self.assertEqual(store.data, {"snapshots": {"keep": "me"}})

        hass2 = FakeHass()
        hass2.data[backup._HASS_DATA_KEY].data = {"snapshots": "junk"}
        with self.assertRaises(RuntimeError):
            asyncio.run(backup.async_save_snapshot(hass2, snap))
        self.assertEqual(
            hass2.data[backup._HASS_DATA_KEY].data, {"snapshots": "junk"})

        # An entry this version cannot validate is preserved verbatim
        # when another snapshot is saved.
        hass3 = FakeHass()
        hass3.data[backup._HASS_DATA_KEY].data = {
            "snapshots": {"future": {"data": {"host": "h"}, "options": []}}}
        asyncio.run(backup.async_save_snapshot(hass3, snap))
        raw = hass3.data[backup._HASS_DATA_KEY].data["snapshots"]
        self.assertIn("future", raw)
        self.assertIn("system:site:site-1", raw)

    def test_valid_snapshots_type_checks(self):
        raw = {"snapshots": {
            "good": {"data": make_data(), "options": {}, "title": "X",
                     "entity_customizations": {}, "saved_at": 1.0},
            "bad_options": {"data": make_data(), "options": [], "title": "X"},
            "bad_title": {"data": make_data(), "options": {}, "title": 7},
            "bad_custom": {"data": make_data(), "options": {}, "title": "X",
                           "entity_customizations": []},
            "bad_saved_at": {"data": make_data(), "options": {}, "title": "X",
                             "saved_at": "yesterday"},
        }}
        self.assertEqual(set(backup._valid_snapshots(raw)), {"good"})

    def test_disabled_by_only_user_captured_and_applied(self):
        entries = {
            "camera.a": types.SimpleNamespace(
                entity_id="camera.a", config_entry_id="e1", unique_id="uid_a",
                name=None, area_id=None, icon=None,
                disabled_by=types.SimpleNamespace(value="config_entry")),
            "camera.b": types.SimpleNamespace(
                entity_id="camera.b", config_entry_id="e1", unique_id="uid_b",
                name=None, area_id=None, icon=None,
                disabled_by=types.SimpleNamespace(value="integration")),
            "camera.c": types.SimpleNamespace(
                entity_id="camera.c", config_entry_id="e1", unique_id="uid_c",
                name=None, area_id=None, icon=None,
                disabled_by=types.SimpleNamespace(value="user")),
        }
        registry = types.SimpleNamespace(entities=entries)
        registry.async_update_entity = lambda eid, **kw: [
            setattr(entries[eid], k, v) for k, v in kw.items()]
        found = backup.collect_entity_customizations(registry, "e1")
        self.assertEqual(found, {"uid_c": {"disabled_by": "user"}})

        for entry in entries.values():
            entry.disabled_by = None
        backup.apply_entity_customizations(registry, "e1", {
            "uid_a": {"disabled_by": "config_entry"},
            "uid_b": {"disabled_by": "integration"},
            "uid_c": {"disabled_by": "user"},
        })
        self.assertIsNone(entries["camera.a"].disabled_by)
        self.assertIsNone(entries["camera.b"].disabled_by)
        self.assertEqual(entries["camera.c"].disabled_by, "user")

    def test_dead_area_does_not_lose_other_fields(self):
        entry = types.SimpleNamespace(
            entity_id="camera.front", config_entry_id="e1",
            unique_id="uid_cam", name=None, area_id=None, icon=None,
            disabled_by=None)
        registry = types.SimpleNamespace(
            entities={"camera.front": entry})

        def update(entity_id, **changes):
            if "area_id" in changes:
                raise ValueError("unknown area")
            for field, value in changes.items():
                setattr(entry, field, value)

        registry.async_update_entity = update
        saved = {"uid_cam": {"name": "Yard", "area_id": "deleted-area",
                             "icon": "mdi:door"}}
        # Registry rejects the dead area: other fields still apply.
        updated = backup.apply_entity_customizations(registry, "e1", saved)
        self.assertEqual(updated, 1)
        self.assertEqual(entry.name, "Yard")
        self.assertEqual(entry.icon, "mdi:door")
        self.assertIsNone(entry.area_id)
        # With a valid-area set, the dead area is skipped up front.
        entry.name = entry.icon = None
        backup.apply_entity_customizations(
            registry, "e1", saved, valid_area_ids={"area1"})
        self.assertEqual(entry.name, "Yard")
        self.assertIsNone(entry.area_id)

    def test_diagnostics_wording_mentions_backup(self):
        diagnostics = _load("diagnostics")
        payload = diagnostics.build_diagnostics_payload(
            home_assistant_version="2026.12",
            config_data=make_data(), config_options={}, snapshot={})
        wording = payload["integration"]["credentials"]
        self.assertIn("settings backup", wording)
        self.assertNotIn("config entry only", wording)


if __name__ == "__main__":
    unittest.main()
