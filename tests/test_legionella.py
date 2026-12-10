"""Read-only anti-legionella sensors (Simple level, every model) and the overdue check."""

import datetime as dt
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.remeha_bluetooth.catalog import (
    BY_KEY,
    DEFAULT_KEYS,
    LEGIONELLA_KEYS,
    decode,
    decode_time_of_day,
    extras_for_model,
    legionella_overdue,
)
from custom_components.remeha_bluetooth.client import RemehaData
from custom_components.remeha_bluetooth.const import DOMAIN
from custom_components.remeha_bluetooth.coordinator import (
    active_controls,
    active_extras,
    legionella_overdue_enabled,
)

ADDR = "00:80:E1:11:22:33"

# Live EHC-16 (Confida) answers via remeha_bluetooth.read_object, 2026-12-10
LIVE = {
    "legionella_frequency": ("00", "off"),         # DP004 0x3604:0
    "legionella_status": ("00", "idle"),           # 0x561E:1
    "legionella_last_run": ("000000000000", None),  # DM070 0x561F:1, never ran
    "legionella_enabled": ("00", False),           # 0x502E:4
    "legionella_setpoint": ("6419", 65.0),         # DP160 0x365D:1
    "legionella_start_day": ("06", "saturday"),    # DP430 0x3686:1
    "legionella_start_time": ("12", "03:00"),      # DP440 0x3687:1
    "legionella_duration": ("0a00", 10),           # DP410 0x3680:1
    "dhw_activity": ("02", "comfort"),             # DM019 0x560F:1
}


def _entry(options, model="EHC-16"):
    return MockConfigEntry(domain=DOMAIN, unique_id=ADDR, title="Heat pump",
                           data={"address": ADDR, "pin": "123456", "model": model},
                           options=options)


@pytest.mark.parametrize("key", LIVE)
def test_decode_live_ehc16(key):
    raw, expected = LIVE[key]
    assert decode(BY_KEY[key], bytes.fromhex(raw)) == expected


def test_time_of_day():
    # AP050 0x3023 (controller clock) read at 2026-12-10 09:20 UTC = 10:19 CET
    assert decode_time_of_day(bytes.fromhex("facc3602443d")) == dt.datetime(
        2026, 12, 10, 10, 19, 5, 850000)
    assert decode_time_of_day(bytes(6)) is None          # never set
    assert decode_time_of_day(b"\x00\x00\x00\x00\xff\xff") is None
    assert decode_time_of_day(bytes.fromhex("facc36")) is None


def test_time10_and_enum_edges():
    assert decode(BY_KEY["legionella_start_time"], b"\x00") == "00:00"
    assert decode(BY_KEY["legionella_start_time"], bytes([143])) == "23:50"
    assert decode(BY_KEY["legionella_start_time"], b"\xff") is None
    assert decode(BY_KEY["legionella_frequency"], b"\x01") == "weekly"
    assert decode(BY_KEY["legionella_frequency"], b"\x03") == "external"
    assert decode(BY_KEY["legionella_status"], b"\x02") == "disinfecting"


def test_legionella_at_simple_level_for_every_model():
    assert set(LEGIONELLA_KEYS) == {k for k in LIVE if k != "dhw_activity"}
    assert set(LEGIONELLA_KEYS) <= set(DEFAULT_KEYS)
    ehc07_absent = {
        "legionella_status",
        "legionella_last_run",
        "legionella_start_day",
        "legionella_start_time",
        "legionella_duration",
    }
    ehc07_present = set(LEGIONELLA_KEYS) - ehc07_absent
    for model in ("EHC-16", "EHC-12", None):
        assert set(LEGIONELLA_KEYS) <= {e.key for e in extras_for_model(model)}
        for mode in ("simple", "tuner"):
            extras = active_extras(_entry({"mode": mode}, model))
            assert set(LEGIONELLA_KEYS) <= {e.key for e in extras}
            assert legionella_overdue_enabled(extras)
    # EHC-07: 5 objects abort with 0x06020000 -> hidden along with overdue check
    assert ehc07_absent.isdisjoint({e.key for e in extras_for_model("EHC-07")})
    for mode in ("simple", "tuner"):
        extras = active_extras(_entry({"mode": mode}, "EHC-07"))
        keys = {e.key for e in extras}
        assert ehc07_present <= keys
        assert ehc07_absent.isdisjoint(keys)
        assert not legionella_overdue_enabled(extras)
    for model in ("EHC-16", "EHC-07"):
        tuner = {e.key for e in active_extras(_entry({"mode": "tuner"}, model))}
        assert "dhw_activity" in tuner
    # main ones on the device page, details under Diagnostic
    for k in ("legionella_frequency", "legionella_status", "legionella_last_run",
              "legionella_enabled"):
        assert not BY_KEY[k].diagnostic
    # read only: nothing writable is added, not even with writing allowed
    assert active_controls(_entry({"mode": "simple"})) == []
    controls = active_controls(_entry({"mode": "simple", "allow_write": True}))
    assert not any(c.key.startswith("legionella") for c in controls)


def test_overdue_logic():
    now = dt.datetime(2026, 12, 10, 12, 0)
    assert legionella_overdue("off", None, now) is None
    assert legionella_overdue("external", None, now) is None
    assert legionella_overdue(None, None, now) is None
    assert legionella_overdue("weekly", None, now) is True  # never ran
    assert legionella_overdue("weekly", now - dt.timedelta(days=7), now) is False
    assert legionella_overdue("weekly", now - dt.timedelta(days=8, hours=1), now) is True
    assert legionella_overdue("daily", now - dt.timedelta(days=1), now) is False
    assert legionella_overdue("daily", now - dt.timedelta(days=3), now) is True
    keys = active_extras(_entry({"mode": "simple"}))
    assert legionella_overdue_enabled(keys)
    assert not legionella_overdue_enabled(
        active_extras(_entry({"mode": "advanced", "extras": ["legionella_frequency"]})))


async def _setup(hass, values, options=None, model="EHC-16"):
    entry = _entry(options or {"mode": "simple"}, model=model)
    entry.add_to_hass(hass)
    client = MagicMock(); client.disconnect = AsyncMock(); client.is_connected = True
    s = MagicMock(); s.device_model = model
    s.read_all = AsyncMock(return_value=RemehaData(dict(values)))
    with patch("custom_components.remeha_bluetooth.coordinator.async_open_session",
               AsyncMock(return_value=(client, s))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_entities_live_values(hass):
    values = {k: v for k, (_raw, v) in LIVE.items()}
    await _setup(hass, values)
    assert hass.states.get("sensor.heat_pump_anti_legionella_schedule").state == "off"
    assert hass.states.get("sensor.heat_pump_anti_legionella_status").state == "idle"
    assert hass.states.get("sensor.heat_pump_last_anti_legionella_run").state == "unknown"
    assert hass.states.get("binary_sensor.heat_pump_anti_legionella_enabled").state == "off"
    assert hass.states.get("sensor.heat_pump_anti_legionella_setpoint").state == "65.0"
    assert hass.states.get("sensor.heat_pump_anti_legionella_start_day").state == "saturday"
    assert hass.states.get("sensor.heat_pump_anti_legionella_start_time").state == "03:00"
    assert hass.states.get("sensor.heat_pump_anti_legionella_duration").state == "10"
    # schedule off -> nothing to be overdue for
    assert hass.states.get("binary_sensor.heat_pump_anti_legionella_overdue").state == "unknown"


async def test_entities_weekly_overdue(hass):
    last = dt_util.now().replace(tzinfo=None, microsecond=0) - dt.timedelta(days=10)
    await _setup(hass, {"legionella_frequency": "weekly", "legionella_last_run": last})
    ts = hass.states.get("sensor.heat_pump_last_anti_legionella_run")
    assert dt_util.parse_datetime(ts.state) == last.replace(
        tzinfo=dt_util.get_default_time_zone())
    over = hass.states.get("binary_sensor.heat_pump_anti_legionella_overdue")
    assert over.state == "on"
    assert over.attributes["max_days"] == 8


async def test_entities_weekly_on_time(hass):
    last = dt_util.now().replace(tzinfo=None) - dt.timedelta(days=2)
    await _setup(hass, {"legionella_frequency": "weekly", "legionella_last_run": last})
    assert hass.states.get("binary_sensor.heat_pump_anti_legionella_overdue").state == "off"


@pytest.mark.parametrize("stored_model", [None, "EHC-16", "EHC-07"])
async def test_ehc07_hides_unsupported_legionella_and_overdue(hass, stored_model):
    values = {"legionella_frequency": "weekly", "legionella_enabled": False,
              "legionella_setpoint": 65.0}
    entry = _entry({"mode": "simple"}, model=stored_model)
    entry.add_to_hass(hass)
    client = MagicMock(); client.disconnect = AsyncMock(); client.is_connected = True
    s = MagicMock(); s.device_model = "EHC-07"
    s.read_all = AsyncMock(return_value=RemehaData(dict(values)))
    with patch("custom_components.remeha_bluetooth.coordinator.async_open_session",
               AsyncMock(return_value=(client, s))):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    unsupported = {
        "legionella_status", "legionella_last_run", "legionella_start_day",
        "legionella_start_time", "legionella_duration",
    }
    s.read_all.assert_awaited()
    for call in s.read_all.await_args_list:
        assert unsupported.isdisjoint({e.key for e in call.args[0]})
    assert hass.states.get("sensor.heat_pump_anti_legionella_schedule").state == "weekly"
    assert hass.states.get("binary_sensor.heat_pump_anti_legionella_enabled").state == "off"
    assert hass.states.get("sensor.heat_pump_anti_legionella_setpoint").state == "65.0"
    for ent in (
        "sensor.heat_pump_anti_legionella_status",
        "sensor.heat_pump_last_anti_legionella_run",
        "sensor.heat_pump_anti_legionella_start_day",
        "sensor.heat_pump_anti_legionella_start_time",
        "sensor.heat_pump_anti_legionella_duration",
        "binary_sensor.heat_pump_anti_legionella_overdue",
    ):
        assert hass.states.get(ent) is None
