"""Protocol, GetList, SDO abort, and EHC-07/EHC-16 decoding tests."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import types
from pathlib import Path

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
        importlib.import_module("remeha_standalone.status"),
    )


P, C, CL, ST = _load_pkg()


class MockGateway:
    """Fake BDR BLE gateway supporting GetList (0x08/0x09) and single reads (0x00/0x01/0x02)."""

    def __init__(
        self,
        objects: dict[tuple[int, int], bytes],
        *,
        aborts: dict[tuple[int, int], int] | None = None,
        getlist_omit: set[tuple[int, int]] | None = None,
        support_getlist: bool = True,
        negack_zero_len: bool = False,
    ) -> None:
        self.objects = objects
        self.aborts = aborts or {}
        self.getlist_omit = getlist_omit or set()
        self.support_getlist = support_getlist
        self.negack_zero_len = negack_zero_len
        self.cbs = {}
        self._tx_asm = P.Reassembler()
        self.getlist_calls = 0
        self.single_calls = 0

    async def start_notify(self, uuid, cb):
        self.cbs[uuid] = cb

    def _emit(self, uuid, data: bytes):
        self.cbs[uuid](None, bytearray(data))

    def _send_body(self, body: bytes):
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
        if data[:8].hex() == "ff01020100020203" or data == P.HS_FINISH:
            self._emit(CL.RSP, b"\xff\x01")
            return

        body = self._tx_asm.feed(data)
        if body is None:
            return
        op = body[5]
        if op == P.OP_READ_REQ:
            self.single_calls += 1
            node = body[7]
            key = (int.from_bytes(body[8:10], "big"), body[10])
            if key in self.objects:
                resp = bytes([1, 2, 0, 0, 0, P.OP_READ_RESP, 0, node]) + body[8:11] + self.objects[key]
            else:
                code = self.aborts.get(key, 0x06020000)
                resp = bytes([1, 2, 0, 0, 0, P.OP_READ_ERROR, 0, node]) + body[8:11] + code.to_bytes(4, "little")
            self._send_body(resp)
            return

        if op == P.OP_GET_LIST_REQ:
            self.getlist_calls += 1
            if not self.support_getlist:
                return
            count = body[7]
            entries = bytearray()
            out_count = 0
            for i in range(count):
                off = 8 + i * 5
                node = body[off + 1]
                index = int.from_bytes(body[off + 2 : off + 4], "big")
                sub = body[off + 4]
                key = (index, sub)
                if key in self.getlist_omit:
                    continue
                out_count += 1
                if key in self.objects:
                    val = self.objects[key]
                    entries.extend([
                        P.OP_READ_RESP, node, (index >> 8) & 0xFF, index & 0xFF, sub, 0x00,
                        (len(val) >> 8) & 0xFF, len(val) & 0xFF,
                    ])
                    entries.extend(val)
                else:
                    code = self.aborts.get(key, 0x06020000)
                    dlen = 0 if self.negack_zero_len else 4
                    entries.extend([
                        P.OP_READ_ERROR, node, (index >> 8) & 0xFF, index & 0xFF, sub, 0x00,
                        0x00, dlen,
                    ])
                    entries.extend(code.to_bytes(4, "little"))
            self._send_body(bytes([1, 2, 0, 0, 0, P.OP_GET_LIST_RESP, 0, out_count]) + bytes(entries))


# Captured responses from a Remeha Elga Ace (EHC-07)
EHC07_FIXTURE: dict[tuple[int, int], bytes] = {
    (0x300F, 0): bytes.fromhex("4548432d30370000"),
    (0x500F, 0): bytes.fromhex("03"),
    (0x5011, 0): bytes.fromhex("1e"),
    (0x500C, 0): bytes.fromhex("2602"),
    (0x5013, 0): bytes.fromhex("e50c"),
    (0x5015, 0): bytes.fromhex("0080"),
    (0x5016, 0): bytes.fromhex("0e"),
    (0x501A, 0): bytes.fromhex("0080"),
    (0x501E, 0): bytes.fromhex("cf02"),
    (0x5028, 0): bytes.fromhex("00"),
    (0x5031, 0): bytes.fromhex("e60c"),
    (0x50A9, 0): bytes.fromhex("d00c"),
    (0x50A7, 0): bytes.fromhex("00"),
    (0x505B, 0): bytes.fromhex("da040000"),
    (0x5044, 0): bytes.fromhex("d60d0000"),
    (0x5045, 0): bytes.fromhex("00000000"),
    (0x5046, 0): bytes.fromhex("11000000"),
    (0x5088, 0): bytes.fromhex("e70d0000"),
    (0x5085, 0): (8832).to_bytes(4, "little"),
    (0x5086, 0): (0).to_bytes(4, "little"),
    (0x5087, 0): (47).to_bytes(4, "little"),
    (0x5089, 0): (8879).to_bytes(4, "little"),
    (0x5065, 0): bytes.fromhex("27070000"),
    (0x507A, 0): bytes.fromhex("c2060000"),
    (0x50DA, 0): bytes.fromhex("3f000000"),
    (0x508A, 0): bytes.fromhex("18"),
    (0x5083, 0): (1712).to_bytes(2, "little"),
    (0x5012, 0): b"\x01",
    (0x502E, 1): b"\x00",
    (0x502E, 7): b"\xff",
    (0x5000, 0): (8243).to_bytes(4, "little"),
    (0x50AD, 0): (3504).to_bytes(4, "little"),
    (0x50AE, 0): (687).to_bytes(4, "little"),
    (0x50AF, 0): (237).to_bytes(4, "little"),
    (0x50B1, 0): (1978).to_bytes(4, "little"),
    (0x5300, 0): (2196).to_bytes(4, "little"),
    (0x530B, 0): (4558).to_bytes(4, "little"),
    (0x530C, 0): (2267).to_bytes(4, "little"),
    (0x530F, 0): bytes.fromhex("47000000"),
    (0x4301, 0): bytes.fromhex("620d"),
    (0x4302, 0): bytes.fromhex("5c0c"),
    (0x4303, 0): bytes.fromhex("d00c"),
    (0x4307, 0): b"\x00",
    (0x4308, 0): b"\x01",
    (0x4309, 0): b"\x00",
    (0x430C, 0): bytes.fromhex("00"),
    (0x430D, 0): bytes.fromhex("00"),
    (0x4314, 0): (3378).to_bytes(2, "little"),
    (0x431E, 0): b"\x01",
    (0x431F, 0): bytes.fromhex("8a14"),
    (0x4320, 0): bytes.fromhex("2808"),
    (0x4328, 0): bytes.fromhex("00"),
    (0x4340, 0): (28).to_bytes(2, "little"),
    (0x434A, 0): bytes.fromhex("01"),
    (0x434B, 0): bytes.fromhex("68"),
    (0x434D, 0): bytes.fromhex("800c"),
    (0x434E, 0): bytes.fromhex("ee02"),
    (0x434F, 0): bytes.fromhex("c201"),
    (0x4350, 0): bytes.fromhex("d20f"),
    (0x4353, 0): bytes.fromhex("1e"),
    (0x4354, 0): bytes.fromhex("4100"),
    (0x4355, 0): bytes.fromhex("e600"),
    (0x5404, 1): (195).to_bytes(2, "little"),
    (0x5408, 1): bytes.fromhex("d00c"),
    (0x5410, 1): bytes.fromhex("03"),
    (0x5413, 1): bytes.fromhex("02"),
    (0x5419, 1): (195).to_bytes(2, "little"),
    (0x541D, 1): bytes.fromhex("01"),
    (0x5436, 1): (1950).to_bytes(2, "little"),
    (0x5601, 0): bytes.fromhex("0080"),
    (0x5610, 0): bytes.fromhex("1815"),
    (0x3416, 1): bytes([10]),
    (0x3414, 1): (200).to_bytes(2, "little"),
    (0x3401, 1): (4500).to_bytes(2, "little"),
    (0x302B, 0): bytes([5]),
}


def test_protocol_vectors_and_reassembly():
    assert P.build_read(0x501D, 0, 1).hex() == "ff0102000000000001501d006fab"
    assert P.tea(bytes.fromhex("34294c40088aea6b"), "big").hex() == "ac7fe88bd97bf669"
    assert P.preauth_reply(bytes.fromhex("002e27e193d9030e")).hex() == "040400dcb8fc60cb65"

    body = bytes([1, 2, 0, 0, 0, 1, 0, 1, 0x50, 0x1D, 0]) + bytes(range(40))
    pkts = P.segment_frame(P.wrap_frame(body))
    assert [p[0] for p in pkts] == [0x00, 0x01, 0xFF]
    asm = P.Reassembler()
    assert asm.feed(pkts[0]) is None
    assert asm.feed(pkts[1]) is None
    assert asm.feed(pkts[2]) == body

    bad = bytearray(pkts[2])
    bad[-1] ^= 0x01
    assert asm.feed(pkts[0]) is None
    assert asm.feed(pkts[1]) is None
    assert asm.feed(bytes(bad)) is None


async def test_elga_ace_full():
    gw = MockGateway(
        EHC07_FIXTURE,
        getlist_omit={(0x3416, 1), (0x3414, 1), (0x3401, 1), (0x302B, 0)},
        negack_zero_len=True,
    )
    sess = CL.RemehaSession(gw)
    await sess.authenticate()
    assert sess.device_model == "EHC-07"

    d = (await sess.read_all(C.EXTRAS)).values
    assert d["status_code"] == 3 and ST.STATUS[d["status_code"]] == "heating"
    assert d["substatus_code"] == 30 and ST.SUBSTATUS[d["substatus_code"]] == "Normal internal setpoint"
    assert d["cop"] == 5.258
    assert d["spf"] == 2.49
    assert d["outdoor_temperature"] == 7.19
    assert d["flow_temperature"] == 33.01
    assert d["heat_pump_flow_temperature"] == 34.26
    assert d["return_temperature"] == 31.64
    assert d["flow_setpoint"] == 32.8
    assert d["dhw_temperature"] is None
    assert d["dhw_setpoint"] == 54.0
    assert d["water_pressure"] == 1.4
    assert d["energy_consumed_total"] == 3559
    assert d["energy_consumed_heating"] == 3542
    assert d["energy_consumed_dhw"] == 0
    assert d["energy_consumed_cooling"] == 17
    assert d["energy_delivered_total"] == 8879
    assert d["energy_delivered_heating"] == 8832
    assert d["energy_delivered_dhw"] == 0
    assert d["energy_delivered_cooling"] == 47
    assert d["energy_consumed_backup"] == 1831
    assert d["energy_delivered_backup"] == 1730
    assert d["energy_consumed_standby"] == 63
    assert d["heat_output"] == 1.242
    assert d["electric_power"] == round(1.242 / 5.258, 3)
    assert d["pump_speed"] == 55.0
    assert d["water_flow"] == 17.12
    assert d["compressor_frequency"] == 30
    assert d["compressor_current"] == 2.8
    assert d["odu_modulation"] == 104
    assert d["condenser_temperature"] == 32.0
    assert d["evaporator_temperature"] == 7.5
    assert d["suction_temperature"] == 4.5
    assert d["discharge_temperature"] == 40.5
    assert d["fan_speed"] == 65
    assert d["eev_opening"] == 230
    assert d["seasonal_efficiency"] == 2.4
    assert d["cop_threshold"] == 2.088
    assert d["control_temperature"] == 33.02
    assert d["zone_flow_setpoint"] == 32.8
    assert d["room_temperature"] == 19.5
    assert d["room_setpoint"] == 19.5
    assert d["calculated_room_setpoint"] == 19.5
    assert d["three_way_valve"] == "ch"
    assert d["season_mode"] == "winter"
    assert d["odu_operating_mode"] == "heating"
    assert d["zone_mode"] == "temporary"
    assert d["zone_activity"] == "comfort"
    assert d["zone_heating_mode"] == "heating"
    assert d["heating_curve_slope"] == 1.0
    assert d["heating_curve_base"] == 20.0
    assert d["max_flow_temperature"] == 45.0
    assert d["low_pressure_warning"] == 0.5
    assert d["cooling_hours"] == 71
    assert d["compressor_running"] is True
    assert d["heating_enabled"] is True
    assert d["backup_1_active"] is False

    for key in (
        "odu_air_temperature", "odu_water_flow", "odu_pump_modulation",
        "odu_flow_temperature", "inverter_temperature", "supply_voltage",
        "defrost_cycles", "defrost_duration",
    ):
        assert d[key] is None

    await sess.read_all(C.EXTRAS)
    assert (1, 0x43B4, 0) in sess._unsupported
    assert (1, 0x43B5, 0) in sess._unsupported
    assert (1, 0x512F, 1) in sess._unsupported

    calls_before = gw.getlist_calls
    await sess.read_all(C.EXTRAS)
    assert gw.getlist_calls - calls_before <= 5


def _ehc16_block() -> bytes:
    """122-byte 0x501D block as an EHC-16 returns it (offsets per BLOCK_POINTS)."""
    b = bytearray(122)
    for off, val in ((0, 3020), (4, 2719), (8, 2856), (12, 1007), (16, 2700),
                     (18, 5091), (22, 5500), (40, 230), (56, 5339)):
        b[off:off + 2] = val.to_bytes(2, "little", signed=True)
    b[78], b[79] = 3, 30
    return bytes(b)


def test_decode_block():
    d = CL.decode_block(_ehc16_block())
    assert d["return_temperature"] == 27.0 and d["water_pressure"] == 2.3
    assert d["cop"] == 5.339 and d["status_code"] == 3
    short = bytearray(_ehc16_block()[:80]); short[78] = 0xFF
    assert CL.decode_block(bytes(short))["status_code"] is None


async def test_confida_ehc16():
    confida = {
        (0x300F, 0): b"EHC-16\x00\x00",
        (0x500F, 0): b"\x04",
        (0x5011, 0): b"\x1e",
        (0x431F, 0): (3210).to_bytes(2, "little"),
        (0x501E, 0): (-525).to_bytes(2, "little", signed=True),
        (0x5013, 0): (4200).to_bytes(2, "little"),
        (0x4301, 0): (4250).to_bytes(2, "little"),
        (0x5015, 0): (0).to_bytes(2, "little"),  # live EHC-16 answers 0 here
        (0x50A9, 0): (4500).to_bytes(2, "little"),
        (0x501A, 0): (4850).to_bytes(2, "little"),
        (0x5610, 0): (5200).to_bytes(2, "little"),
        (0x5016, 0): bytes([18]),
        (0x512F, 1): (2305).to_bytes(4, "little"),
        (0x512C, 1): (1500).to_bytes(4, "little"),
        (0x512D, 1): (805).to_bytes(4, "little"),
        (0x5089, 0): (840).to_bytes(4, "little"),
        (0x5085, 0): (560).to_bytes(4, "little"),
        (0x5086, 0): (280).to_bytes(4, "little"),
        (0x43B5, 0): (9).to_bytes(2, "little"),
        (0x43B4, 0): (36).to_bytes(2, "little"),
        (0x5147, 1): (364).to_bytes(2, "little"),
        (0x501D, 0): _ehc16_block(),
    }
    sess = CL.RemehaSession(MockGateway(confida))
    await sess.authenticate()
    assert sess.device_model == "EHC-16"
    d = (await sess.read_all([
        C.BY_KEY["electric_power"], C.BY_KEY["heat_output"], C.BY_KEY["seasonal_efficiency"],
    ])).values
    # Core values come from the 0x501D block on EHC-16 (values from a live capture)
    assert d["cop"] == 5.339
    assert d["outdoor_temperature"] == 10.07
    assert d["return_temperature"] == 27.0
    assert d["water_pressure"] == 2.3
    assert d["flow_setpoint"] == 30.2
    assert d["status_code"] == 3 and d["substatus_code"] == 30
    assert d["energy_consumed_total"] == 230.5
    assert d["spf"] == 3.64
    assert d["electric_power"] == 0.9
    assert d["heat_output"] == 3.6
    assert d["seasonal_efficiency"] == 3.64


async def test_single_read_fallback_and_backup_gating():
    objs = dict(EHC07_FIXTURE)
    objs[(0x430C, 0)] = b"\x01"
    sess = CL.RemehaSession(MockGateway(objs, support_getlist=False))
    sess._batch_timeout = 0.15
    sess._single_timeout = 0.5
    await sess.authenticate()
    d = (await sess.read_all([C.BY_KEY["electric_power"], C.BY_KEY["heat_output"]])).values
    assert sess._getlist_supported is False
    assert d["heat_output"] == 1.242
    assert d["electric_power"] is None

    objs[(0x4308, 0)] = b"\x00"
    objs[(0x430C, 0)] = b"\x00"
    d2 = (await sess.read_all([C.BY_KEY["electric_power"], C.BY_KEY["heat_output"]])).values
    assert d2["electric_power"] == 0.0


def test_model_filtering():
    ehc07 = {e.key for e in C.extras_for_model("EHC-07")}
    ehc16 = {e.key for e in C.extras_for_model("EHC-16")}
    all_keys = {e.key for e in C.extras_for_model(None)}
    absent = {
        "supply_voltage", "odu_water_flow", "odu_pump_modulation",
        "odu_flow_temperature", "odu_air_temperature", "inverter_temperature",
        "defrost_cycles", "defrost_duration",
        "legionella_status", "legionella_last_run", "legionella_start_day",
        "legionella_start_time", "legionella_duration",
    }
    assert absent.isdisjoint(ehc07)
    assert absent.issubset(ehc16)
    assert ehc16 == all_keys - {"backup_power"}  # Confida has no backup boiler
    assert len(ehc07) == len(all_keys) - len(absent)
    assert "backup_power" in ehc07


def test_translations():
    for fname in ("strings.json", "translations/en.json", "translations/nl.json"):
        data = json.loads((PKG_DIR / fname).read_text(encoding="utf-8"))
        for e in C.EXTRAS:
            platform = "binary_sensor" if e.binary else "sensor"
            assert e.key in data["entity"][platform]
            assert e.key in data["selector"]["extras"]["options"]
            if e.enum_map:
                states = data["entity"][platform][e.key].get("state", {})
                for st in set(e.enum_map.values()) | {"unknown"}:
                    assert st in states


if __name__ == "__main__":
    test_protocol_vectors_and_reassembly()
    test_model_filtering()
    asyncio.run(test_elga_ace_full())
    asyncio.run(test_confida_ehc16())
    asyncio.run(test_single_read_fallback_and_backup_gating())
    test_translations()
    print("ok")
