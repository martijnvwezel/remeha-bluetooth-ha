"""Session on top of a connected (and bonded) BleakClient.

Runs the two handshakes and reads CANopen objects via GetList (op 0x08)
with single-read fallback. No Home Assistant imports.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import protocol as P
from .catalog import Extra, decode_raw

if TYPE_CHECKING:
    from bleak import BleakClient

_LOGGER = logging.getLogger(__name__)

REQ = "496b1b03-cebc-4d59-9c32-14ea88c266f9"
RSP = "ab9af948-fb86-492d-820d-bdea2dcb7ecf"
PRE_TRIGGER = "94e54dc4-f69a-4c0c-8a6f-cc8f3135c665"
PRE_CHAL = "69092300-a182-4fea-803b-24ada406da8a"
PRE_RESP = "f1ca5aeb-02cd-44a8-972b-44b6e7250d0b"
PRE_ACK = "e2c47825-6dff-4d79-b74a-5bdc4f4661cf"

DEFAULT_NODE = 1
GETLIST_BATCH_SIZE = 16
MAX_UNSUPPORTED_STRIKES = 2


class AuthError(Exception):
    """A handshake or session read with the gateway failed."""


# Core datapoints: (key, index, sub, vtype, scale, fallback)
# fallback is None or (index, sub, vtype, scale)
CORE_POINTS: tuple[
    tuple[str, int, int, str, float, tuple[int, int, str, float] | None], ...
] = (
    ("status_code", 0x500F, 0, "u8", 1, None),
    ("substatus_code", 0x5011, 0, "u8", 1, None),
    ("cop", 0x431F, 0, "u16", 1000, (0x43C3, 0, "i16", 1000)),
    ("outdoor_temperature", 0x501E, 0, "i16", 100, None),
    ("flow_temperature", 0x5013, 0, "i16", 100, None),
    ("heat_pump_flow_temperature", 0x4301, 0, "i16", 100, None),
    ("return_temperature", 0x5015, 0, "i16", 100, (0x4302, 0, "i16", 100)),
    ("flow_setpoint", 0x50A9, 0, "u16", 100, None),
    ("dhw_temperature", 0x501A, 0, "i16", 100, (0x5601, 0, "i16", 100)),
    ("dhw_setpoint", 0x5610, 0, "u16", 100, None),
    ("water_pressure", 0x5016, 0, "u8", 10, None),
    ("energy_consumed_total", 0x512F, 1, "u32", 10, (0x5088, 0, "u32", 1)),
    ("energy_consumed_heating", 0x512C, 1, "u32", 10, (0x5044, 0, "u32", 1)),
    ("energy_consumed_dhw", 0x512D, 1, "u32", 10, (0x5045, 0, "u32", 1)),
    ("energy_delivered_total", 0x5089, 0, "u32", 1, None),
    ("energy_delivered_heating", 0x5085, 0, "u32", 1, None),
    ("energy_delivered_dhw", 0x5086, 0, "u32", 1, None),
)


@dataclass
class RemehaData:
    values: dict[str, float | int | bool | str | None] = field(default_factory=dict)


class RemehaSession:
    def __init__(self, client: BleakClient) -> None:
        self._c = client
        self._rsp: asyncio.Queue[bytes] = asyncio.Queue()
        self._chal: asyncio.Queue[bytes] = asyncio.Queue()
        self._ack: asyncio.Queue[bytes] = asyncio.Queue()
        self.device_model: str | None = None
        self._unsupported: set[tuple[int, int, int]] = set()
        self._abort_strikes: dict[tuple[int, int, int], int] = {}
        self._single_only: set[tuple[int, int, int]] = set()
        self._primary_ok: set[str] = set()
        self._getlist_supported: bool | None = None
        self._batch_timeout = 6.0
        self._single_timeout = 3.0

    async def _notify(self, uuid: str, queue: asyncio.Queue) -> None:
        def cb(_char, data: bytearray) -> None:
            queue.put_nowait(bytes(data))

        for attempt in range(3):
            try:
                await self._c.start_notify(uuid, cb)
                return
            except Exception as err:  # noqa: BLE001
                # CCCD may already be enabled from a previous session
                if "UNLIKELY" in str(err).upper() or attempt == 2:
                    _LOGGER.debug("start_notify %s: %s (continuing)", uuid[:8], err)
                    return
                await asyncio.sleep(0.5)

    async def _write(self, uuid: str, data: bytes) -> None:
        await self._c.write_gatt_char(uuid, data, response=True)

    @staticmethod
    def _drain(q: asyncio.Queue) -> None:
        while not q.empty():
            q.get_nowait()

    async def authenticate(self) -> None:
        """Subscribe, pre-auth handshake, STL session handshake."""
        await self._notify(RSP, self._rsp)
        await self._notify(PRE_CHAL, self._chal)
        await self._notify(PRE_ACK, self._ack)
        await asyncio.sleep(0.3)

        await self._write(PRE_TRIGGER, b"")
        try:
            chal = await asyncio.wait_for(self._chal.get(), 5)
            await self._write(PRE_RESP, P.preauth_reply(chal))
            ack = await asyncio.wait_for(self._ack.get(), 5)
        except asyncio.TimeoutError as err:
            raise AuthError("No answer on pre-auth") from err
        if ack != b"\x01":
            raise AuthError(f"Pre-auth refused ({ack.hex()})")

        self._drain(self._rsp)
        await self._write(REQ, P.HS_OPEN)
        challenge = None
        try:
            for _ in range(4):
                challenge = P.stl_challenge(await asyncio.wait_for(self._rsp.get(), 5))
                if challenge:
                    break
            if not challenge:
                raise AuthError("No session challenge")
            await self._write(REQ, P.stl_auth_reply(challenge))
            await asyncio.wait_for(self._rsp.get(), 5)
            await self._write(REQ, P.HS_FINISH)
            await asyncio.wait_for(self._rsp.get(), 5)
        except asyncio.TimeoutError as err:
            raise AuthError("Session handshake timed out") from err
        _LOGGER.debug("Session open")

        # Read controller name (e.g. "EHC-07", "EHC-16")
        try:
            resp = await self.read_detail(0x300F, 0, DEFAULT_NODE, timeout=2.0)
            if resp and not resp.is_abort and resp.data:
                name = resp.data.split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
                if name and name.isprintable():
                    self.device_model = name
                    _LOGGER.debug("Controller model: %s", self.device_model)
        except Exception:  # noqa: BLE001
            pass

    async def read_detail(
        self,
        index: int,
        sub: int = 0,
        element: int = DEFAULT_NODE,
        timeout: float = 4.0,
    ) -> P.SingleResponse | None:
        """Read one object and return SingleResponse or None on timeout."""
        self._drain(self._rsp)
        asm = P.Reassembler()
        await self._write(REQ, P.build_read(index, sub, element))
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                pkt = await asyncio.wait_for(self._rsp.get(), max(0.1, left))
            except asyncio.TimeoutError:
                break
            body = asm.feed(pkt)
            if body is None:
                continue
            resp = P.parse_single_response(body)
            if resp is not None and resp.index == index and resp.sub == sub:
                return resp
            asm.reset()
        return None

    async def read(
        self,
        index: int,
        sub: int = 0,
        element: int = DEFAULT_NODE,
        timeout: float = 4.0,
    ) -> bytes | None:
        """Read one object; returns its data bytes or None on timeout / abort."""
        resp = await self.read_detail(index, sub, element, timeout=timeout)
        if resp is None or resp.is_abort:
            return None
        return resp.data

    async def read_batch(
        self,
        items: list[tuple[int, int, int]],
        timeout: float = 6.0,
    ) -> tuple[dict[tuple[int, int, int], bytes], dict[tuple[int, int, int], int]] | None:
        """Read up to 100 objects in one GetListRequest (op 0x08 -> 0x09)."""
        if not items:
            return {}, {}
        self._drain(self._rsp)
        asm = P.Reassembler()
        req_set = set(items)
        for seg in P.build_get_list(items):
            await self._write(REQ, seg)
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                pkt = await asyncio.wait_for(self._rsp.get(), max(0.1, left))
            except asyncio.TimeoutError:
                break
            body = asm.feed(pkt)
            if body is None:
                continue
            parsed = P.parse_get_list_response(body, req_set)
            if parsed is None:
                asm.reset()
                continue
            ok, aborts = parsed
            if (ok or aborts) and (set(ok) | set(aborts)) & req_set:
                return ok, aborts
            asm.reset()
        return None

    def _record_abort(self, key: tuple[int, int, int], abort_code: int, *, from_getlist: bool) -> None:
        if from_getlist and (abort_code == 0 or abort_code in P.GETLIST_INCOMPATIBLE_ABORTS):
            self._single_only.add(key)
            return
        if abort_code in P.PERMANENT_SDO_ABORTS:
            strikes = self._abort_strikes.get(key, 0) + 1
            self._abort_strikes[key] = strikes
            if strikes >= MAX_UNSUPPORTED_STRIKES:
                self._unsupported.add(key)
                _LOGGER.debug("Skipping unsupported 0x%04X:%02X (abort 0x%08X)", key[1], key[2], abort_code)

    async def _fetch_objects(
        self, keys: list[tuple[int, int, int]]
    ) -> tuple[dict[tuple[int, int, int], bytes], dict[tuple[int, int, int], int]]:
        unique: list[tuple[int, int, int]] = []
        seen: set[tuple[int, int, int]] = set()
        for k in keys:
            if k not in seen and k not in self._unsupported:
                seen.add(k)
                unique.append(k)

        ok_all: dict[tuple[int, int, int], bytes] = {}
        aborts_all: dict[tuple[int, int, int], int] = {}
        single_queue: list[tuple[int, int, int]] = []

        if self._getlist_supported is False:
            single_queue.extend(unique)
        else:
            bulk = [k for k in unique if k not in self._single_only]
            single_queue.extend(k for k in unique if k in self._single_only)

            for i in range(0, len(bulk), GETLIST_BATCH_SIZE):
                chunk = bulk[i : i + GETLIST_BATCH_SIZE]
                if len(chunk) == 1:
                    single_queue.extend(chunk)
                    continue

                res = await self.read_batch(chunk, timeout=self._batch_timeout)
                if res is None:
                    res = await self.read_batch(chunk, timeout=self._batch_timeout)

                if res is None:
                    if self._getlist_supported is None:
                        self._getlist_supported = False
                        _LOGGER.debug("GetList timed out; falling back to single reads")
                        single_queue.extend(bulk[i:])
                        break
                    single_queue.extend(chunk)
                    continue

                self._getlist_supported = True
                ok, aborts = res
                for k, data in ok.items():
                    ok_all[k] = data
                    self._abort_strikes.pop(k, None)
                for k, code in aborts.items():
                    aborts_all[k] = code
                    self._record_abort(k, code, from_getlist=True)
                    if k in self._single_only and k not in self._unsupported:
                        single_queue.append(k)

                # Config objects (0x3xxx) omitted from GetList are fetched individually.
                returned = set(ok) | set(aborts)
                for k in chunk:
                    if k not in returned and k not in self._unsupported:
                        self._single_only.add(k)
                        single_queue.append(k)

        seen_single: set[tuple[int, int, int]] = set()
        for k in single_queue:
            if k in ok_all or k in self._unsupported or k in seen_single:
                continue
            seen_single.add(k)
            resp = await self.read_detail(k[1], k[2], k[0], timeout=self._single_timeout)
            if resp is None:
                continue
            if resp.is_abort:
                code = resp.abort_code or 0
                aborts_all[k] = code
                self._record_abort(k, code, from_getlist=False)
            else:
                ok_all[k] = resp.data
                self._abort_strikes.pop(k, None)

        return ok_all, aborts_all

    async def read_all(self, extras: tuple[Extra, ...] | list[Extra] = ()) -> RemehaData:
        """Read the standard values plus the chosen optional datapoints."""
        to_read: list[tuple[int, int, int]] = []
        extra_keys = {e.key for e in extras}

        for key, idx, sub, _vt, _sc, fb in CORE_POINTS:
            pk = (DEFAULT_NODE, idx, sub)
            if pk not in self._unsupported:
                to_read.append(pk)
            if fb is not None and key not in self._primary_ok:
                fk = (DEFAULT_NODE, fb[0], fb[1])
                if fk not in self._unsupported:
                    to_read.append(fk)

        if "spf_direct" not in self._primary_ok and (DEFAULT_NODE, 0x508A, 0) not in self._unsupported:
            to_read.append((DEFAULT_NODE, 0x508A, 0))

        for extra in extras:
            pk = (DEFAULT_NODE, extra.index, extra.sub)
            if pk not in self._unsupported:
                to_read.append(pk)
            if extra.fallback is not None and extra.key not in self._primary_ok:
                fk = (DEFAULT_NODE, extra.fallback[0], extra.fallback[1])
                if fk not in self._unsupported:
                    to_read.append(fk)

        # Fallback inputs for deriving electric_power (AM047 / HM031) when HM161 is absent
        if "electric_power" in extra_keys and "electric_power" not in self._primary_ok:
            for aux in ((DEFAULT_NODE, 0x505B, 0), (DEFAULT_NODE, 0x4308, 0), (DEFAULT_NODE, 0x430C, 0)):
                if aux not in self._unsupported:
                    to_read.append(aux)

        raw_ok, _ = await self._fetch_objects(to_read)
        if not raw_ok:
            raise AuthError("No monitoring data from the gateway")

        values: dict[str, float | int | bool | str | None] = {}

        for key, idx, sub, vtype, scale, fb in CORE_POINTS:
            pk = (DEFAULT_NODE, idx, sub)
            val = None
            if pk in raw_ok:
                if key == "substatus_code" and len(raw_ok[pk]) == 1:
                    val = raw_ok[pk][0]
                else:
                    val = decode_raw(vtype, raw_ok[pk], scale)
                if val is not None:
                    self._primary_ok.add(key)
            if val is None and fb is not None:
                fk = (DEFAULT_NODE, fb[0], fb[1])
                if fk in raw_ok:
                    val = decode_raw(fb[2], raw_ok[fk], fb[3])
            values[key] = val

        used = values.get("energy_consumed_total")
        made = values.get("energy_delivered_total")
        if isinstance(used, (int, float)) and used > 0 and isinstance(made, (int, float)):
            values["spf"] = round(made / used, 2)
            self._primary_ok.add("spf_direct")
        else:
            values["spf"] = decode_raw("u8", raw_ok.get((DEFAULT_NODE, 0x508A, 0)), 10)

        for extra in extras:
            pk = (DEFAULT_NODE, extra.index, extra.sub)
            val = None
            if pk in raw_ok:
                val = decode_raw(extra.vtype, raw_ok[pk], extra.scale, extra.enum_map)
                if val is not None:
                    self._primary_ok.add(extra.key)
            if val is None and extra.fallback is not None:
                fk = (DEFAULT_NODE, extra.fallback[0], extra.fallback[1])
                if fk in raw_ok:
                    val = decode_raw(extra.fallback[2], raw_ok[fk], extra.fallback[3], extra.enum_map)
            values[extra.key] = val

        if "electric_power" in extra_keys and values.get("electric_power") is None:
            comp_on = decode_raw("bool", raw_ok.get((DEFAULT_NODE, 0x4308, 0)))
            backup1_on = decode_raw("bool", raw_ok.get((DEFAULT_NODE, 0x430C, 0)))
            heat_out = values.get("heat_output")
            if heat_out is None:
                heat_out = decode_raw("u32", raw_ok.get((DEFAULT_NODE, 0x505B, 0)), 1000)
            cop = values.get("cop")
            if comp_on is False:
                values["electric_power"] = 0.0
            elif isinstance(heat_out, (int, float)):
                if heat_out <= 0:
                    values["electric_power"] = 0.0
                elif isinstance(cop, (int, float)) and cop > 0.5 and not backup1_on:
                    values["electric_power"] = round(heat_out / cop, 3)

        return RemehaData(values)
