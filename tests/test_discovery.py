"""Tests for 0x502B menu discovery, V1/V2 parsing, bounds, and session.read_menu.

No Home Assistant imports: can run standalone via `python3 tests/test_discovery.py`.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import json
import sys
import types
from pathlib import Path

import pytest

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "remeha_bluetooth"


def _load_pkg():
    if "remeha_standalone" not in sys.modules:
        pkg = types.ModuleType("remeha_standalone")
        pkg.__path__ = [str(PKG_DIR)]
        sys.modules["remeha_standalone"] = pkg
    return (
        importlib.import_module("remeha_standalone.protocol"),
        importlib.import_module("remeha_standalone.catalog"),
        importlib.import_module("remeha_standalone.client"),
        importlib.import_module("remeha_standalone.controls"),
        importlib.import_module("remeha_standalone.menu_controls"),
        importlib.import_module("remeha_standalone.discovery"),
    )


P, C, CL, CTL, MC, D = _load_pkg()


def pack_menu_block(
    records: list[tuple[int, int, int, int, int, int]],
    rw_level: int = 0,
) -> bytes:
    """Build a V2 0x502B payload from (index, sub, data_len, min_raw, max_raw, step_raw)."""
    out = bytearray(len(records).to_bytes(2, "little") + b"\x00\x00")
    for idx, sub, dlen, mn, mx, step in records:
        rec = bytearray(15)
        rec[0] = 0
        rec[1] = dlen
        rec[2:4] = idx.to_bytes(2, "little")
        rec[4:8] = (mn & 0xFFFFFFFF).to_bytes(4, "little")
        rec[8:12] = (mx & 0xFFFFFFFF).to_bytes(4, "little")
        rec[12] = sub
        rec[13] = step
        rec[14] = rw_level
        out.extend(rec)
    return bytes(out)


def _auth_ack_frame(granted: int) -> bytes:
    body = bytes([0x01, 0x02, 0x01, 0x00, 0x02, 0x03, 0x03, 0xFF, granted, 0xFF, 0x01])
    return bytes([0xFF]) + P.wrap_frame(body)


def test_parse_stl_auth_ack():
    # Live wire capture from BDR Thermea RUB v2.01 (level 4)
    assert P.parse_stl_auth_ack(bytes.fromhex("FF01020100020303FF04FF015438")) == 4
    assert P.parse_stl_auth_ack(_auth_ack_frame(2)) == 2
    assert P.parse_stl_auth_ack(_auth_ack_frame(0)) == 0
    # Short mock replies and corrupt CRCs return None
    assert P.parse_stl_auth_ack(b"\xff\x01") is None
    bad = bytearray(_auth_ack_frame(4))
    bad[-1] ^= 0xFF
    assert P.parse_stl_auth_ack(bytes(bad)) is None


def test_parse_menu_descriptors_and_bounds():
    payload = pack_menu_block([
        (0x232F, 0, 1, 5, 60, 1),                   # HP047 u8
        (0x2331, 0, 2, 0x0000F448, 0, 50),          # HP049 i16 zero-extended -3000..0
        (0x2332, 0, 2, 0xFFFFFFFF, 10, 5),          # i16 -1..10
        (0x231E, 0, 2, 0xFFFFFFFF, 0xFFFFFFFF, 0),  # absent bounds
        (0x2333, 0, 2, 100, 50, 1),                 # invalid min > max
    ], rw_level=2)
    descs = P.parse_menu_descriptors(2, payload)
    assert len(descs) == 5
    assert (descs[0].block, descs[0].level, descs[0].index, descs[0].sub) == (2, 2, 0x232F, 0)
    assert (descs[0].rw_level, descs[0].type_id, descs[0].unit_id, descs[0].scale_id, descs[0].code) == (
        2, None, None, None, ""
    )
    assert P.MenuDescriptor.from_list(descs[0].to_list()) == descs[0]
    # Legacy 8-field rows still deserialize cleanly
    assert P.MenuDescriptor.from_list([2, 0x232F, 0, 1, 5, 60, 1, 2]) == descs[0]
    with pytest.raises(ValueError):
        P.MenuDescriptor.from_list([1, 2, 3])

    assert P.descriptor_bounds(descs[0].min_raw, descs[0].max_raw, "u8") == (5, 60)
    assert P.descriptor_bounds(descs[1].min_raw, descs[1].max_raw, "i16") == (-3000, 0)
    assert P.descriptor_bounds(descs[2].min_raw, descs[2].max_raw, "i16") == (-1, 10)
    assert P.descriptor_bounds(descs[3].min_raw, descs[3].max_raw, "u16") is None
    assert P.descriptor_bounds(descs[3].min_raw, descs[3].max_raw, "i16") is None
    assert P.descriptor_bounds(descs[4].min_raw, descs[4].max_raw, "i16") is None
    assert P.descriptor_bounds(0x000000F6, 10, "i8") == (-10, 10)
    assert P.descriptor_bounds(0xFFFFFF9C, 100, "i32") == (-100, 100)
    assert P.parse_menu_descriptors(1, b"\x01\x00") == []
    # Unknown menu version is ignored instead of mis-parsing
    assert P.parse_menu_descriptors(1, b"\x01\x00\x09\x00" + bytes(22)) == []


def test_parse_live_ehc07_v1_records():
    # Captured live from a Remeha Elga Ace (EHC-07) with 0x502D = 0x01 (22-byte V1 records)
    v1_payload = bytes.fromhex(
        "05000100"
        "00011734000000000a00000001050100034350323430"  # CP240 0x3417:1, 0..10 step 1
        "00012f23000000003c00000000050104034850303437"  # HP047 0x232F:0, 0..60 step 1
        "00013023000000003c00000000050104034850303438"  # HP048 0x2330:0, 0..60 step 1
        "0002312348f400000000000000033201014850303439"  # HP049 0x2331:0, -30..0 step 0.5
        "0002093000000000ff7f000000060105074150303039"  # AP009 0x3009:0, u16 h x2 (not in menu_controls)
    )
    descs = P.parse_menu_descriptors(2, v1_payload)
    assert len(descs) == 5
    # Verify V1 self-describing fields (byte 13=type, 14=step, 15=unit, 16=scale, 17..21=code)
    assert (descs[3].rw_level, descs[3].type_id, descs[3].unit_id, descs[3].scale_id, descs[3].code) == (
        0, 0x03, 0x01, 0x01, "HP049"
    )
    assert (descs[4].type_id, descs[4].unit_id, descs[4].scale_id, descs[4].code) == (
        0x06, 0x05, 0x07, "AP009"
    )
    assert P.MenuDescriptor.from_list(descs[4].to_list()) == descs[4]

    extras, controls = D.build_discovered_menu(descs, model="EHC-07", lang="en")
    ek = {e.key: e for e in extras}
    ck = {c.key: c for c in controls}
    assert (ck["m_3417_1"].min, ck["m_3417_1"].max, ck["m_3417_1"].step) == (0.0, 10.0, 1.0)
    assert (ck["m_232f_0"].min, ck["m_232f_0"].max, ck["m_232f_0"].step) == (0.0, 60.0, 1.0)
    assert (ck["m_2330_0"].min, ck["m_2330_0"].max, ck["m_2330_0"].step) == (0.0, 60.0, 1.0)
    assert (ck["m_2331_0"].min, ck["m_2331_0"].max, ck["m_2331_0"].step) == (-30.0, 0.0, 0.5)
    # AP009 is not in menu_controls.py; decoded purely from V1 descriptor with gain=2
    ap009 = ck["m_3009_0"]
    assert (ap009.code, ap009.name, ap009.unit, ap009.vtype) == ("AP009", "", "h", "u16")
    assert (ap009.min, ap009.max, ap009.step) == (0.0, 65534.0, 2.0)
    assert ap009.encode(10) == b"\x05\x00"
    assert C.decode(ap009.as_extra(), b"\x05\x00") == 10.0
    assert D.format_generated_label(ap009.code, ap009.name, ap009.index) == "AP009"
    assert ek["r_3009_0"].unit == "h" and ek["r_3009_0"].device_class == "duration"


def test_menu_controls_and_v1_ha_units():
    allowed_units = {
        "temperature": {"°C", "°F", "K"},
        "energy": {"Wh", "kWh", "MWh", "MJ", "GJ"},
        "power": {"W", "kW"},
        "pressure": {"Pa", "hPa", "kPa", "bar", "cbar", "mbar", "mmHg", "inHg", "psi"},
        "volume_flow_rate": {"L/min", "m³/h", "ft³/min", "L/h", "gal/min"},
        "volume": {"L", "mL", "m³", "ft³", "CCF", "fl. oz.", "gal"},
        "frequency": {"Hz", "kHz", "MHz", "GHz"},
        "current": {"A", "mA"},
        "voltage": {"V", "mV"},
        "duration": {"d", "h", "min", "s", "ms"},
        "timestamp": {None},
        "enum": {None},
    }
    measurement_only = {
        "temperature", "power", "pressure", "current", "voltage", "frequency", "volume_flow_rate",
    }
    total_only = {"energy", "volume"}

    # Every existing menu_controls.py + controls.py entry (as V2) resolves cleanly
    known_descs = [
        P.MenuDescriptor(2, c.index, c.sub, 0, 0, 10, 1, 0)
        for c in (*MC.MENU_CONTROLS, *CTL.CONTROLS)
    ]
    # Every V1 (type_id, gain_id, unit_id) combination across P/S/C blocks
    v1_descs = []
    synth_idx = 0x2E00
    for block in (1, 6, 11):
        for type_id, vtype in D._V1_TYPE_MAP.items():
            width = D._INT_SPEC[vtype][0]
            for scale_id in D._V1_GAIN_MAP:
                for unit_id in D._V1_UNIT_MAP:
                    v1_descs.append(P.MenuDescriptor(
                        block, synth_idx, 0, width, 0, 10, 1, 0,
                        type_id, unit_id, scale_id, "XX001",
                    ))
                    synth_idx += 1

    for descs in (known_descs, v1_descs):
        extras, controls = D.build_discovered_menu(descs, model=None, lang="en")
        for ex in extras:
            if ex.device_class is not None:
                assert ex.unit in allowed_units[ex.device_class], (ex.key, ex.device_class, ex.unit)
                if ex.state_class == "total_increasing":
                    assert ex.device_class not in measurement_only, (ex.key, ex.device_class)
                if ex.state_class == "measurement":
                    assert ex.device_class not in total_only, (ex.key, ex.device_class)
            if ex.enum_map:
                assert all(len(v) <= 255 for v in ex.enum_map.values())
        for ctl in controls:
            assert 0x2000 <= ctl.index < 0x4000
            if ctl.platform == "number":
                assert ctl.min <= ctl.max and ctl.step > 0
            elif ctl.platform == "select":
                assert ctl.options and all(len(v) <= 255 for v in ctl.options.values())

    # Every menu_controls.py entry must produce a writable control when discovered
    _ex_k, ctl_k = D.build_discovered_menu(known_descs, model=None)
    assert {c.key for c in ctl_k} == {c.key for c in MC.MENU_CONTROLS}


def test_build_discovered_menu_read_and_write():
    descs = [
        # Matched via existing menu_controls.py (live bounds override EHC-16 defaults)
        P.MenuDescriptor(2, 0x231E, 0, 2, 0, 600, 1, 0),            # HP030 u16
        P.MenuDescriptor(2, 0x232F, 0, 1, 0, 60, 1, 0),             # HP047 u8 (0..60 vs 5..60)
        P.MenuDescriptor(2, 0x2330, 0, 1, 0, 60, 1, 0),             # HP048 u8 (0..60 vs 5..250)
        P.MenuDescriptor(2, 0x2331, 0, 2, 0xFFFFF448, 0, 50, 0),    # HP049 i16 -30..0 step 0.5
        P.MenuDescriptor(3, 0x235B, 0, 2, 0, 3000, 100, 0),         # HP091 u16 0..30 step 1.0
        P.MenuDescriptor(2, 0x231D, 0, 2, 0, 3, 1, 0),              # HP029 2-byte enum
        P.MenuDescriptor(3, 0x3001, 0, 1, 1, 11, 1, 0),             # AP001 enum filtered 1..11 on write
        P.MenuDescriptor(2, 0x3687, 1, 1, 0, 143, 1, 0),            # DP440 time10
        # Duplicate code (AP111) -> disambiguated with (1) / (2)
        P.MenuDescriptor(2, 0x2014, 1, 1, 0, 2, 1, 0),
        P.MenuDescriptor(2, 0x2014, 2, 1, 0, 2, 1, 0),
        # V2 CP080 array -> same code, disambiguated with (1) / (2)
        P.MenuDescriptor(2, 0x340C, 1, 2, 50, 300, 5, 0),
        P.MenuDescriptor(2, 0x340C, 2, 2, 50, 300, 5, 0),
        # V1 CP140 array -> distinct codes CP140 / CP141 from device (no redundant suffix)
        P.MenuDescriptor(1, 0x3412, 1, 2, 200, 300, 5, 0, 0x06, 0x01, 0x02, "CP140"),
        P.MenuDescriptor(1, 0x3412, 2, 2, 200, 300, 5, 0, 0x06, 0x01, 0x02, "CP141"),
        # V1-only entries (not in menu_controls.py)
        P.MenuDescriptor(4, 0x235D, 0, 2, 4000, 6000, 100, 0, 0x06, 0x01, 0x01, "HP093"),  # u16 °C x0.01
        P.MenuDescriptor(2, 0x2278, 1, 1, 0x000000F6, 10, 1, 0, 0x02, 0x00, 0x03, "GP090"),  # i8 -10..10
        P.MenuDescriptor(2, 0x304A, 0, 20, 0xFFFFFFFF, 0xFFFFFFFF, 1, 0, 0x0A, 0x00, 0x03, "AP089"),  # str RO
        P.MenuDescriptor(1, 0x365E, 1, 6, 0xFFFFFFFF, 0xFFFFFFFF, 1, 0, 0x0A, 0x00, 0x03, "DP170"),   # tod RO
        # Curated controls (HP000, AP017) -> readable only, not duplicated in write
        P.MenuDescriptor(2, 0x2300, 0, 2, 0xFFFFFC18, 2000, 50, 0),
        P.MenuDescriptor(1, 0x3013, 0, 1, 0, 1, 1, 0),
        # Curated extra + control (CP230) -> not duplicated in either
        P.MenuDescriptor(2, 0x3416, 1, 1, 1, 40, 1, 0),
        # Must NEVER be writable
        P.MenuDescriptor(1, 0x1000, 0, 4, 0, 100, 1, 0, 0x07, 0x00, 0x03, "ID000"),  # outside 0x2000..0x3FFF
        P.MenuDescriptor(5, 0x2332, 0, 2, 0, 2000, 50, 0),                           # Level-5 block
        P.MenuDescriptor(6, 0x501E, 0, 2, 0, 100, 1, 0),                             # Core AM027
        P.MenuDescriptor(6, 0x431F, 0, 2, 0, 1000, 1, 0),                            # Core HM031
        P.MenuDescriptor(11, 0x5020, 0, 2, 0, 100, 1, 0, 0x06, 0x13, 0x03, "AC017"), # Counter in kW -> no total_increasing
        P.MenuDescriptor(6, 0x5199, 0, 4, 0, 100, 1, 0, 0x07, 0x18, 0x03, "AM099"),  # Signal in kWh -> no measurement
        # Invalid / unknown descriptors skipped cleanly
        P.MenuDescriptor(2, 0x3FFE, 0, 1, 0, 10, 1, 0, 0x05, 0x00, 0x99, "XX099"),   # unknown V1 scale_id
        P.MenuDescriptor(2, 0x3FFD, 0, 4, 0, 10, 1, 0, 0x05, 0x00, 0x03, "XX098"),   # mismatched data_len for u8
        P.MenuDescriptor(2, 0x3FFF, 0, 1, 0, 10, 1, 0),                              # unknown V2 index
    ]
    extras, controls = D.build_discovered_menu(descs, model="EHC-07", lang="en")
    ek = {e.key: e for e in extras}
    ck = {c.key: c for c in controls}

    # Read + write both contain HP030, HP047, HP048, HP049, HP091
    for suffix in ("231e_0", "232f_0", "2330_0", "2331_0", "235b_0"):
        assert f"r_{suffix}" in ek
        assert f"m_{suffix}" in ck

    # HP047 / HP048 live EHC-07 bounds override hardcoded EHC-16 bounds
    hp047 = ck["m_232f_0"]
    assert (hp047.min, hp047.max, hp047.step, hp047.unit) == (0.0, 60.0, 1.0, "min")
    assert "buitentemp" in hp047.name_nl.lower()
    assert hp047.encode(0) == b"\x00"
    with pytest.raises(ValueError):
        hp047.encode(61)
    assert (ck["m_2330_0"].min, ck["m_2330_0"].max) == (0.0, 60.0)

    # HP049 signed i16 bounds
    hp049 = ck["m_2331_0"]
    assert (hp049.min, hp049.max, hp049.step) == (-30.0, 0.0, 0.5)
    assert hp049.encode(-10.5) == (-1050).to_bytes(2, "little", signed=True)

    # 2-byte enum encoding & decoding from menu_controls.py
    hp029 = ck["m_231d_0"]
    assert hp029.platform == "select" and hp029.raw_size == 2
    assert hp029.options[3] == "3: Ketel is Backup"
    assert hp029.encode(hp029.options[3]) == b"\x03\x00"
    assert C.decode(hp029.as_extra(), b"\x03\x00") == "3: Ketel is Backup"

    # AP001 enum filtered on write (1..11), unfiltered on read (0..13)
    assert 0 not in ck["m_3001_0"].options and 10 in ck["m_3001_0"].options
    assert 0 in ek["r_3001_0"].enum_map and 13 in ek["r_3001_0"].enum_map

    # DP440 -> time10
    assert ck["m_3687_1"].platform == "time"
    assert ck["m_3687_1"].encode(dt.time(3, 20)) == bytes([20])

    # Disambiguation: duplicate codes get (sub), distinct V1 codes do not
    assert ck["m_2014_1"].name.endswith("(1)") and ck["m_2014_2"].name.endswith("(2)")
    assert ck["m_340c_1"].name.endswith("(1)") and ck["m_340c_2"].name.endswith("(2)")
    assert (ck["m_3412_1"].code, ck["m_3412_2"].code) == ("CP140", "CP141")
    assert not ck["m_3412_2"].name.endswith("(2)")

    # V1-only HP093 & GP090 (i8)
    hp093 = ck["m_235d_0"]
    assert (hp093.code, hp093.name, hp093.unit, hp093.min, hp093.max, hp093.step) == (
        "HP093", "", "°C", 40.0, 60.0, 1.0
    )
    gp090 = ck["m_2278_1"]
    assert (gp090.min, gp090.max) == (-10.0, 10.0)
    assert gp090.encode(-5) == (-5).to_bytes(1, "little", signed=True)
    assert C.decode(gp090.as_extra(), b"\xfb") == -5

    # V1-only VisibleString & TOD are readable only
    assert "r_304a_0" in ek and "m_304a_0" not in ck
    assert C.decode(ek["r_304a_0"], b"Remeha\x00garbage") == "Remeha"
    assert C.decode(ek["r_304a_0"], b"\x00\x00") is None
    assert len(C.decode(ek["r_304a_0"], b"a" * 300)) == 255
    assert "r_365e_1" in ek and "m_365e_1" not in ck and ek["r_365e_1"].device_class == "timestamp"

    # Curated controls & switch read-only fallback
    assert "r_2300_0" in ek and "m_2300_0" not in ck
    assert ek["r_2300_0"].name == "Bivalent temperature" and ek["r_2300_0"].name_nl == "Bivalente temperatuur"
    assert "r_3013_0" in ek and "m_3013_0" not in ck
    assert ek["r_3013_0"].enum_map == {0: "off", 1: "on"}

    # Deduplication & safety exclusions
    assert "r_3416_1" not in ek and "m_3416_1" not in ck
    assert "m_1000_0" not in ck and "r_1000_0" in ek
    assert "m_2332_0" not in ck and "r_2332_0" not in ek
    assert "r_501e_0" not in ek and "r_431f_0" not in ek
    assert ek["r_5020_0"].state_class is None  # power counter must not use total_increasing
    assert ek["r_5199_0"].state_class is None  # energy signal must not use measurement
    for skipped in ("3ffe_0", "3ffd_0", "3fff_0"):
        assert f"r_{skipped}" not in ek and f"m_{skipped}" not in ck


def test_format_generated_label():
    assert D.format_generated_label("HP047", "Delay", 0x232F) == "HP047 Delay"
    assert D.format_generated_label("HP093", "", 0x235D) == "HP093"
    assert D.format_generated_label("", "Custom", 0x3000) == "Custom (0x3000)"
    assert D.format_generated_label("", "", 0x3000) == "0x3000"


def test_read_value_not_clamped_by_descriptor_bounds():
    # u16 with narrow 0x502B bounds 0..1000 must still decode 3546 without clamping
    ex = C.Extra("r_test", "Test", "Test", "HM999", 0x4399, 0, "u16", 1000, generated=True)
    assert C.decode(ex, (3546).to_bytes(2, "little")) == 3.546


def test_review_edge_cases():
    # 1. Enum bounds excluding all known options (AP002 has {0, 1}) -> omit writable, keep read-only
    ex, ct = D.build_discovered_menu([
        P.MenuDescriptor(2, 0x3002, 0, 1, 2, 3, 1, 0),
    ], model="EHC-07")
    assert any(e.key == "r_3002_0" for e in ex)
    assert not any(c.key == "m_3002_0" for c in ct)

    # 2. Matched codec wire-width mismatch omits BOTH read-only and writable entities
    ex_w, ct_w = D.build_discovered_menu([
        P.MenuDescriptor(2, 0x232F, 0, 2, 0, 60, 1, 0),    # HP047 u8 advertised as 2B
        P.MenuDescriptor(2, 0x3002, 0, 4, 0, 1, 1, 0),     # AP002 enum advertised as 4B
        P.MenuDescriptor(2, 0x235E, 0, 2, 0, 143, 1, 0),   # HP094 time10 advertised as 2B
    ], model="EHC-16")
    assert ex_w == () and ct_w == ()

    # 3. Discovered time10 preserves bounds and step and enforces them on encode()
    _ex_t, ct_t = D.build_discovered_menu([
        P.MenuDescriptor(2, 0x3687, 1, 1, 36, 132, 6, 0),  # DP440: 06:00..22:00, step 60 min
    ], model="EHC-16")
    dp440 = ct_t[0]
    assert (dp440.min, dp440.max, dp440.step) == (36, 132, 6)
    assert dp440.encode(dt.time(6, 0)) == bytes([36])
    assert dp440.encode(dt.time(7, 0)) == bytes([42])
    assert dp440.encode(dt.time(22, 0)) == bytes([132])
    for bad_time in (dt.time(0, 0), dt.time(5, 50), dt.time(22, 10), dt.time(6, 10)):
        with pytest.raises(ValueError):
            dp440.encode(bad_time)

    # Midnight-only generated time10 (0..0) stays strictly 00:00
    _ex_m, ct_m = D.build_discovered_menu([
        P.MenuDescriptor(2, 0x3687, 1, 1, 0, 0, 1, 0),
    ], model="EHC-16")
    assert ct_m[0].encode(dt.time(0, 0)) == b"\x00"
    with pytest.raises(ValueError):
        ct_m[0].encode(dt.time(0, 10))


class MenuGateway:
    """Fake gateway implementing auth ACK granted level, 0x502C/D, and 0x502B."""

    def __init__(
        self,
        blocks: dict[int, bytes],
        *,
        granted: int = 4,
        supported_ver: bytes | None = b"\x01\x02",
        current_ver: bytes = b"\x01",
        aborts: dict[int, list[int]] | None = None,
        drop_subs: set[int] | None = None,
    ) -> None:
        self.blocks = blocks
        self.granted = granted
        self.supported_ver = supported_ver
        self.current_ver = current_ver
        self.aborts = {k: list(v) for k, v in (aborts or {}).items()}
        self.drop_subs = drop_subs or set()
        self.cbs = {}
        self.writes: list[tuple[int, int, bytes]] = []
        self.requested_subs: list[int] = []
        self._asm = P.Reassembler()

    async def start_notify(self, uuid, cb):
        self.cbs[uuid] = cb

    def _emit(self, uuid, data: bytes):
        self.cbs[uuid](None, bytearray(data))

    def _send(self, body: bytes):
        for pkt in P.segment_frame(P.wrap_frame(body)):
            self._emit(CL.RSP, pkt)

    async def write_gatt_char(self, uuid, data: bytes, response=True):
        if uuid == CL.PRE_TRIGGER:
            self._emit(CL.PRE_CHAL, bytes(8))
            return
        if uuid == CL.PRE_RESP:
            self._emit(CL.PRE_ACK, b"\x01")
            return
        if data == P.HS_OPEN:
            self._emit(CL.RSP, bytes.fromhex("ff01020100020103") + bytes(8) + b"\x00\x00")
            return
        if data[:8].hex() == "ff01020100020203":
            self._emit(CL.RSP, _auth_ack_frame(self.granted))
            return
        if data == P.HS_FINISH:
            self._emit(CL.RSP, b"\xff\x01")
            return

        body = self._asm.feed(data)
        if body is None:
            return
        op, node = body[5], body[7]
        idx, sub = int.from_bytes(body[8:10], "big"), body[10]
        if op == P.OP_WRITE_REQ:
            val = bytes(body[11:])
            self.writes.append((idx, sub, val))
            if (idx, sub) == (P.MENU_USE_VER_INDEX, 0):
                self.current_ver = val
            self._send(bytes([1, 2, 0, 0, 0, P.OP_WRITE_RESP, 0, node]) + body[8:11])
            return
        if op != P.OP_READ_REQ:
            return
        if (idx, sub) == (0x300F, 0):
            self._send(bytes([1, 2, 0, 0, 0, 1, 0, node]) + body[8:11] + b"EHC-07\x00")
            return
        if (idx, sub) == (P.MENU_SUP_VER_INDEX, 0):
            if self.supported_ver is not None:
                self._send(bytes([1, 2, 0, 0, 0, 1, 0, node]) + body[8:11] + self.supported_ver)
            else:
                self._send(bytes([1, 2, 0, 0, 0, 2, 0, node]) + body[8:11] + (0x06020000).to_bytes(4, "little"))
            return
        if (idx, sub) == (P.MENU_USE_VER_INDEX, 0):
            self._send(bytes([1, 2, 0, 0, 0, 1, 0, node]) + body[8:11] + self.current_ver)
            return
        if idx == P.MENU_DESC_INDEX:
            self.requested_subs.append(sub)
            if sub in self.drop_subs:
                return
            if self.aborts.get(sub):
                code = self.aborts[sub].pop(0)
                self._send(bytes([1, 2, 0, 0, 0, 2, 0, node]) + body[8:11] + code.to_bytes(4, "little"))
                return
            if sub in self.blocks:
                self._send(bytes([1, 2, 0, 0, 0, 1, 0, node]) + body[8:11] + self.blocks[sub])
            else:
                self._send(bytes([1, 2, 0, 0, 0, 2, 0, node]) + body[8:11] + (0x06090011).to_bytes(4, "little"))


async def test_session_read_menu_negotiates_retries_and_respects_level():
    # Cold-rebooted board at 0x502D = 0x00 negotiates V2 (0x02) when supported
    recs = [(0x232F + i, 0, 1, 5, 60, 1) for i in range(8)]
    gw = MenuGateway(
        {2: pack_menu_block(recs), 6: pack_menu_block([(0x5020, 0, 2, 0, 100, 1)])},
        granted=2,
        current_ver=b"\x00",
        aborts={2: [P.MENU_BUSY_ABORT]},  # transient busy on first try -> retry succeeds
    )
    sess = CL.RemehaSession(gw)
    await sess.authenticate()
    assert sess.granted_level == 2
    descs = await sess.read_menu(timeout=1.0, retries=2, retry_delay=0.0)
    assert descs is not None and len(descs) == 9
    assert gw.writes == [(P.MENU_USE_VER_INDEX, 0, b"\x02")]
    # Only levels 1..2 queried (never 3, 4, 5, 8, 9, 10, 13, 14, 15)
    assert set(gw.requested_subs) == {1, 2, 6, 7, 11, 12}

    # Second call skips writing 0x502D because it is already 0x02
    gw.writes.clear()
    await sess.read_menu(timeout=1.0, retries=0, retry_delay=0.0)
    assert gw.writes == []

    # V1-only board at 0x502D = 0x00 selects V1 (0x01)
    v1_block = bytes.fromhex("01000100" + "00012f23000000003c00000000050104034850303437")
    gw_v1_cold = MenuGateway({2: v1_block}, granted=2, supported_ver=b"\x01", current_ver=b"\x00")
    s_cold = CL.RemehaSession(gw_v1_cold)
    await s_cold.authenticate()
    d_cold = await s_cold.read_menu(timeout=1.0, retries=0, retry_delay=0.0)
    assert d_cold is not None and len(d_cold) == 1 and d_cold[0].code == "HP047"
    assert gw_v1_cold.writes == [(P.MENU_USE_VER_INDEX, 0, b"\x01")]

    # Board already in V1 (0x01) is read without writing 0x502D
    gw_v1 = MenuGateway({2: v1_block}, granted=2, current_ver=b"\x01")
    s_v1 = CL.RemehaSession(gw_v1)
    await s_v1.authenticate()
    d_v1 = await s_v1.read_menu(timeout=1.0, retries=0, retry_delay=0.0)
    assert d_v1 is not None and len(d_v1) == 1 and d_v1[0].index == 0x232F and d_v1[0].code == "HP047"
    assert gw_v1.writes == []


async def test_session_read_menu_missing_and_timeout():
    gw_missing = MenuGateway({}, supported_ver=None, aborts={1: [P.MENU_MISSING_ABORT]})
    s1 = CL.RemehaSession(gw_missing)
    await s1.authenticate()
    assert await s1.read_menu(timeout=0.5, retries=0, retry_delay=0.0) == []
    assert gw_missing.requested_subs == [1]

    gw_timeout = MenuGateway({}, supported_ver=None, drop_subs={1})
    s2 = CL.RemehaSession(gw_timeout)
    await s2.authenticate()
    assert await s2.read_menu(timeout=0.1, retries=1, retry_delay=0.0) is None
    assert len(gw_timeout.requested_subs) == 2


async def test_session_auth_rejected_level_zero():
    gw = MenuGateway({}, granted=0)
    sess = CL.RemehaSession(gw)
    with pytest.raises(CL.AuthError):
        await sess.authenticate()


def test_refresh_menu_translation_keys():
    for fname in ("strings.json", "translations/en.json", "translations/nl.json"):
        data = json.loads((PKG_DIR / fname).read_text(encoding="utf-8"))
        assert "refresh_menu" in data["services"]
        assert data["services"]["refresh_menu"]["name"]
        assert data["services"]["refresh_menu"]["description"]


if __name__ == "__main__":
    test_parse_stl_auth_ack()
    test_parse_menu_descriptors_and_bounds()
    test_parse_live_ehc07_v1_records()
    test_menu_controls_and_v1_ha_units()
    test_build_discovered_menu_read_and_write()
    test_format_generated_label()
    test_read_value_not_clamped_by_descriptor_bounds()
    test_review_edge_cases()
    test_refresh_menu_translation_keys()
    asyncio.run(test_session_read_menu_negotiates_retries_and_respects_level())
    asyncio.run(test_session_read_menu_missing_and_timeout())
    asyncio.run(test_session_auth_rejected_level_zero())
    print("ok")
