"""Home Assistant integration tests for live 0x502B menu discovery."""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.remeha_bluetooth import protocol as P
from custom_components.remeha_bluetooth.client import RemehaData
from custom_components.remeha_bluetooth.const import DOMAIN

ADDR = "00:80:E1:11:22:44"

EHC07_MENU = [
    P.MenuDescriptor(2, 0x231E, 0, 2, 0, 600, 1, 0),            # HP030
    P.MenuDescriptor(2, 0x232F, 0, 1, 0, 60, 1, 0),             # HP047 (live EHC-07 range 0..60)
    P.MenuDescriptor(2, 0x2330, 0, 1, 0, 60, 1, 0),             # HP048 (live EHC-07 range 0..60)
    P.MenuDescriptor(3, 0x235B, 0, 2, 0, 3000, 100, 0),         # HP091
    P.MenuDescriptor(2, 0x2300, 0, 2, 0xFFFFFC18, 2000, 50, 0), # HP000 (curated control)
    P.MenuDescriptor(2, 0x3687, 1, 1, 0, 143, 1, 0),            # DP440 (time10)
    P.MenuDescriptor(4, 0x235D, 0, 2, 4000, 6000, 100, 0, 0x06, 0x01, 0x01, "HP093"),  # V1-only
    P.MenuDescriptor(1, 0x1000, 0, 4, 0, 100, 1, 0, 0x07, 0x00, 0x03, "ID000"),        # V1 read-only
    P.MenuDescriptor(6, 0x431F, 0, 2, 0, 1000, 1, 0),           # HM031 (core)
]

VALUES = {
    "cop": 4.2,
    "status_code": 3,
    "substatus_code": 30,
    "r_232f_0": 8,
    "m_232f_0": 8,
    "r_235b_0": 4.0,
    "m_3687_1": 18,  # 03:00
}


def _mock_session(menu=EHC07_MENU, granted=4):
    client = MagicMock()
    client.disconnect = AsyncMock()
    client.is_connected = True
    s = MagicMock()
    s.device_model = "EHC-07"
    s.granted_level = granted
    s.read_all = AsyncMock(return_value=RemehaData(dict(VALUES)))
    s.read_menu = AsyncMock(return_value=list(menu) if menu is not None else None)
    s.write = AsyncMock(side_effect=lambda idx, sub, raw: raw)
    return client, s


async def test_ehc07_discovery_options_entities_cache_and_refresh(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDR, title="Heat pump",
        data={"address": ADDR, "pin": "123456", "model": "EHC-07"},
        options={"mode": "simple"},
    )
    entry.add_to_hass(hass)
    client, s = _mock_session()

    with patch("custom_components.remeha_bluetooth.coordinator.async_open_session",
               AsyncMock(return_value=(client, s))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        # Simple mode does not scan 0x502B at startup
        s.read_menu.assert_not_awaited()

        # Opening Advanced discovers 0x502B and populates both read and write dropdowns
        r = await hass.config_entries.options.async_init(entry.entry_id)
        r = await hass.config_entries.options.async_configure(
            r["flow_id"], {"mode": "advanced", "allow_write": True, "reset_selection": False}
        )
        assert r["step_id"] == "advanced"
        assert s.read_menu.await_count == 1

        schema = {str(k): v for k, v in r["data_schema"].schema.items()}
        extra_vals = {opt["value"] for opt in schema["extras"].config["options"]}
        ctl_vals = {opt["value"] for opt in schema["controls"].config["options"]}
        assert {"r_231e_0", "r_232f_0", "r_2330_0", "r_235b_0", "r_235d_0", "r_2300_0"} <= extra_vals
        assert {"m_231e_0", "m_232f_0", "m_2330_0", "m_235b_0", "m_235d_0", "m_3687_1"} <= ctl_vals
        assert "m_2300_0" not in ctl_vals   # curated HP000 not duplicated
        assert "m_1000_0" not in ctl_vals   # CANopen header not writable
        assert "m_431f_0" not in ctl_vals   # signal not writable

        # Enable discovered read + write entities (reload uses cached Store, no 2nd scan)
        r = await hass.config_entries.options.async_configure(
            r["flow_id"],
            {"extras": ["r_232f_0", "r_235b_0"], "controls": ["m_232f_0", "m_3687_1"]},
        )
        assert r["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert s.read_menu.await_count == 1

        reg = er.async_get(hass)
        sens_id = reg.async_get_entity_id("sensor", DOMAIN, f"{ADDR}_r_232f_0")
        num_id = reg.async_get_entity_id("number", DOMAIN, f"{ADDR}_m_232f_0")
        time_id = reg.async_get_entity_id("time", DOMAIN, f"{ADDR}_m_3687_1")
        assert sens_id and num_id and time_id

        st_s = hass.states.get(sens_id)
        assert st_s is not None and st_s.state == "8"
        assert st_s.attributes["unit_of_measurement"] == "min"

        st_n = hass.states.get(num_id)
        assert st_n is not None and float(st_n.state) == 8.0
        assert (st_n.attributes["min"], st_n.attributes["max"]) == (0.0, 60.0)

        await hass.services.async_call(
            "number", "set_value", {"entity_id": num_id, "value": 15}, blocking=True
        )
        s.write.assert_awaited_with(0x232F, 0, b"\x0f")

        assert hass.states.get(time_id).state == "03:00:00"
        await hass.services.async_call(
            "time", "set_value", {"entity_id": time_id, "time": "03:20:00"}, blocking=True
        )
        s.write.assert_awaited_with(0x3687, 1, bytes([20]))

        # refresh_menu forces a fresh 0x502B read and reloads cleanly
        resp = await hass.services.async_call(
            DOMAIN, "refresh_menu", {}, blocking=True, return_response=True
        )
        await hass.async_block_till_done()
        assert s.read_menu.await_count == 2
        assert resp["descriptors"] == len(EHC07_MENU)
        assert resp["granted_level"] == 4


async def test_preserve_saved_selections_on_failed_discovery_and_domain_migration(hass):
    # Pre-register a stale number entity for m_3687_1 (DP440 before u8 -> time10 change)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDR, title="Heat pump",
        data={"address": ADDR, "pin": "123456", "model": "EHC-07"},
        options={
            "mode": "advanced",
            "allow_write": True,
            "extras": ["r_232f_0"],
            "controls": ["m_232f_0", "m_3687_1"],
        },
    )
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    stale_num = reg.async_get_or_create("number", DOMAIN, f"{ADDR}_m_3687_1", config_entry=entry)

    # Discovery fails (returns None): stale number stays preserved and options flow keeps placeholders
    client, s_fail = _mock_session(menu=None)
    with patch("custom_components.remeha_bluetooth.coordinator.async_open_session",
               AsyncMock(return_value=(client, s_fail))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert reg.async_get(stale_num.entity_id) is not None

        r = await hass.config_entries.options.async_init(entry.entry_id)
        r = await hass.config_entries.options.async_configure(
            r["flow_id"], {"mode": "advanced", "allow_write": True, "reset_selection": False}
        )
        schema = {str(k): v for k, v in r["data_schema"].schema.items()}
        assert "r_232f_0" in {o["value"] for o in schema["extras"].config["options"]}
        assert "m_232f_0" in {o["value"] for o in schema["controls"].config["options"]}
        r = await hass.config_entries.options.async_configure(
            r["flow_id"],
            {"extras": ["r_232f_0"], "controls": ["m_232f_0", "m_3687_1"]},
        )
        assert r["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert "r_232f_0" in entry.options["extras"]
        assert "m_232f_0" in entry.options["controls"]

        # Explicit reset omits unresolved placeholders
        r = await hass.config_entries.options.async_init(entry.entry_id)
        r = await hass.config_entries.options.async_configure(
            r["flow_id"], {"mode": "advanced", "allow_write": True, "reset_selection": True}
        )
        schema_r = {str(k): v for k, v in r["data_schema"].schema.items()}
        assert "r_232f_0" not in {o["value"] for o in schema_r["extras"].config["options"]}
        hass.config_entries.options.async_abort(r["flow_id"])
        assert await hass.config_entries.async_unload(entry.entry_id)

    # Once discovery succeeds, stale number.m_3687_1 is removed and replaced by time.m_3687_1
    client2, s_ok = _mock_session()
    with patch("custom_components.remeha_bluetooth.coordinator.async_open_session",
               AsyncMock(return_value=(client2, s_ok))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert reg.async_get(stale_num.entity_id) is None
        assert reg.async_get_entity_id("time", DOMAIN, f"{ADDR}_m_3687_1") is not None
