"""Remeha / BDR Thermea BLE DirectChannel protocol.

Pure Python, no Home Assistant or bleak imports.
"""

from __future__ import annotations

from dataclasses import dataclass

START = 0xFF
CHANNEL_CAN = 0x01
FUNC_READ = 0x02

OP_READ_REQ = 0x00
OP_READ_RESP = 0x01
OP_READ_ERROR = 0x02
OP_GET_LIST_REQ = 0x08
OP_GET_LIST_RESP = 0x09
OP_WRITE_REQ = 0x04
OP_WRITE_RESP = 0x05
OP_WRITE_ERROR = 0x06

# SDO abort codes a write can return (LE on the wire)
WRITE_ABORTS = {
    0x06010002: "read-only",
    0x06020000: "object does not exist",
    0x06090030: "value out of range",
    0x06090031: "value too high",
    0x06090032: "value too low",
    0x08000020: "cannot store",
    0x08000021: "local control",
    0x08000022: "wrong device state",
}

MAX_BLE_CHUNK = 19  # 1 seq byte + 19 payload bytes (MTU 23)
MAX_RX_FRAME_LEN = 8192

MENU_DESC_INDEX = 0x502B     # varApMenuDescriptor (sub 1..15: V1 22-byte or V2 15-byte entries)
MENU_SUP_VER_INDEX = 0x502C  # varApSupportedMenuStructure
MENU_USE_VER_INDEX = 0x502D  # varApUsedMenuStructureVersion
MENU_VERSION_V1 = 1
MENU_VERSION_V2 = 2
MENU_BUSY_ABORT = 0x08000000
MENU_MISSING_ABORT = 0x06020000

PERMANENT_SDO_ABORTS = frozenset({
    0x06020000,  # object does not exist
    0x06090011,  # sub-index does not exist
    0x06010000,  # unsupported access
    0x06010001,  # write-only
})

GETLIST_INCOMPATIBLE_ABORTS = frozenset({
    0x06040043,
    0x06070010,
})

_M = 0xFFFFFFFF
_K = 0x15EFA43F
_DELTA = 0x9E3779B9
AUTH_LEVEL = 4

HS_OPEN = bytes.fromhex("ff0102010002000323d6")
HS_FINISH = bytes.fromhex("ff01020100000003ff582a00e544")


@dataclass(frozen=True)
class SingleResponse:
    op: int
    node: int
    index: int
    sub: int
    data: bytes
    abort_code: int | None = None

    @property
    def is_abort(self) -> bool:
        return self.op == OP_READ_ERROR


def crc16_modbus(data: bytes) -> int:
    """CRC-16/MODBUS."""
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc & 0xFFFF


def wrap_frame(body: bytes) -> bytes:
    """Append big-endian CRC-16/MODBUS to a frame body."""
    crc = crc16_modbus(body)
    return body + bytes([(crc >> 8) & 0xFF, crc & 0xFF])


def segment_frame(frame: bytes, chunk_size: int = MAX_BLE_CHUNK) -> list[bytes]:
    """Split a frame into <=20-byte BLE packets (seq 0x00.., final 0xFF)."""
    if not frame:
        return []
    chunks = [frame[i:i + chunk_size] for i in range(0, len(frame), chunk_size)]
    last = len(chunks) - 1
    return [
        bytes([START if i == last else (i & 0xFF)]) + chunk
        for i, chunk in enumerate(chunks)
    ]


def _frame(body: bytes) -> bytes:
    return bytes([START]) + wrap_frame(body)


def build_read(index: int, sub: int = 0, element: int = 1) -> bytes:
    """Single-object read request (op 0x00)."""
    body = bytes([
        CHANNEL_CAN, FUNC_READ, 0x00, 0x00, 0x00, OP_READ_REQ, 0x00,
        element & 0xFF, (index >> 8) & 0xFF, index & 0xFF, sub & 0xFF,
    ])
    return _frame(body)


def build_write(index: int, sub: int, value: bytes, element: int = 1) -> bytes:
    """Single-object write request (op 0x04); value is little-endian raw bytes."""
    if not value or len(value) > 4:
        raise ValueError("write value must be 1..4 bytes")
    body = bytes([
        CHANNEL_CAN, FUNC_READ, 0x00, 0x00, 0x00, OP_WRITE_REQ, 0x00,
        element & 0xFF, (index >> 8) & 0xFF, index & 0xFF, sub & 0xFF,
    ]) + bytes(value)
    return _frame(body)


MAX_WRITE_VALUE = 64


def build_write_segments(index: int, sub: int, value: bytes, element: int = 1) -> list[bytes]:
    """Write request (op 0x04) as BLE packets; values over 4 bytes (Structs such as a
    19-byte time-program day) are split like GetList: seq 0x00, 0x01, ..., final 0xFF."""
    if not value or len(value) > MAX_WRITE_VALUE:
        raise ValueError(f"write value must be 1..{MAX_WRITE_VALUE} bytes")
    if len(value) <= 4:
        return [build_write(index, sub, value, element)]
    body = bytes([
        CHANNEL_CAN, FUNC_READ, 0x00, 0x00, 0x00, OP_WRITE_REQ, 0x00,
        element & 0xFF, (index >> 8) & 0xFF, index & 0xFF, sub & 0xFF,
    ]) + bytes(value)
    return segment_frame(wrap_frame(body))


@dataclass(frozen=True)
class WriteResponse:
    node: int
    index: int
    sub: int
    ok: bool
    abort_code: int | None = None

    @property
    def reason(self) -> str:
        if self.ok:
            return "accepted"
        code = self.abort_code or 0
        return f"abort 0x{code:08X} {WRITE_ABORTS.get(code, '')}".strip()


def parse_write_response(body: bytes) -> WriteResponse | None:
    """Parse a write response: op 0x05 (empty) = accepted, op 0x06 + 4-byte LE SDO abort."""
    if len(body) < 11 or body[0] != CHANNEL_CAN or body[1] != FUNC_READ:
        return None
    if body[4] != 0x00 or body[5] not in (OP_WRITE_RESP, OP_WRITE_ERROR):
        return None
    ok = body[5] == OP_WRITE_RESP
    data = body[11:]
    code = None if ok else (int.from_bytes(data[:4], "little") if len(data) >= 4 else 0)
    return WriteResponse(
        node=body[7], index=int.from_bytes(body[8:10], "big"), sub=body[10],
        ok=ok, abort_code=code,
    )


def build_get_list(items: list[tuple[int, int, int]]) -> list[bytes]:
    """Segmented GetListRequest (op 0x08) for up to 100 (node, index, sub) tuples."""
    if not items or len(items) > 100:
        raise ValueError(f"GetList item count must be 1..100, got {len(items)}")
    body = bytearray([
        CHANNEL_CAN, FUNC_READ, 0x00, 0x00, 0x00, OP_GET_LIST_REQ, 0x00, len(items),
    ])
    for node, index, sub in items:
        body.extend((
            0x00,
            node & 0xFF,
            (index >> 8) & 0xFF,
            index & 0xFF,
            sub & 0xFF,
        ))
    return segment_frame(wrap_frame(bytes(body)))


def tea(challenge8: bytes, endian: str, level: int = AUTH_LEVEL) -> bytes:
    """TEA variant used by both handshakes (8 bytes -> 8 bytes, no key)."""
    v0 = int.from_bytes(challenge8[0:4], endian)
    v1 = int.from_bytes(challenge8[4:8], endian)
    a = b = level
    s = _DELTA
    for _ in range(32):
        a = (a + (((_K + ((b << 4) & _M)) & _M) ^ ((v0 + (b >> 5)) & _M)
                  ^ ((b + s) & _M))) & _M
        b = (b + (((v1 + ((a << 4) & _M)) & _M) ^ ((s + a) & _M)
                  ^ ((level + (a >> 5)) & _M))) & _M
        s = (s + _DELTA) & _M
    return a.to_bytes(4, endian) + b.to_bytes(4, endian)


def preauth_reply(challenge8: bytes) -> bytes:
    """Reply for the GATT pre-auth challenge: 0x04 + TEA little-endian."""
    return bytes([AUTH_LEVEL]) + tea(challenge8, "little")


def stl_auth_reply(challenge8: bytes) -> bytes:
    """Frame with the STL session auth reply (TEA big-endian)."""
    body = bytes.fromhex("01020100020203") + bytes([0xFF, AUTH_LEVEL]) + tea(
        challenge8, "big"
    )
    return _frame(body)


def stl_challenge(pkt: bytes) -> bytes | None:
    """Extract the 8-byte challenge from the HS_OPEN response."""
    if len(pkt) >= 17 and pkt[:8].hex() == "ff01020100020103":
        return pkt[8:16]
    return None


def parse_stl_auth_ack(pkt: bytes) -> int | None:
    """Extract granted auth level (0..5) from a valid single-frame RUB unlock ACK.

    Returns None when the packet is not a full CRC-checked RUB ACK frame.
    """
    body = Reassembler().feed(pkt)
    if body is not None and len(body) >= 9 and body[:7] == b"\x01\x02\x01\x00\x02\x03\x03":
        return body[8]
    return None


@dataclass(frozen=True)
class MenuDescriptor:
    """One entry from 0x502B (V1 22-byte or V2 15-byte varApMenuDescriptor)."""

    block: int     # 1..5 Parameters, 6..10 Signals, 11..15 Counters (level = (block-1)%5 + 1)
    index: int
    sub: int
    data_len: int
    min_raw: int   # raw uint32 LE slot
    max_raw: int   # raw uint32 LE slot
    step_raw: int
    rw_level: int = 0             # V2 only (byte 14); 0 for V1
    type_id: int | None = None    # V1 only (byte 13, CANopen data type ID)
    unit_id: int | None = None    # V1 only (byte 15, unit code)
    scale_id: int | None = None   # V1 only (byte 16, scale/gain code)
    code: str = ""                # V1 only (bytes 17..21, ASCII parameter code)

    @property
    def level(self) -> int:
        return ((self.block - 1) % 5) + 1

    def to_list(self) -> list[int | str | None]:
        return [
            self.block, self.index, self.sub, self.data_len,
            self.min_raw, self.max_raw, self.step_raw, self.rw_level,
            self.type_id, self.unit_id, self.scale_id, self.code,
        ]

    @classmethod
    def from_list(cls, row: list[int | str | None]) -> MenuDescriptor:
        if len(row) not in (8, 12):
            raise ValueError(f"Expected 8 or 12 descriptor fields, got {len(row)}")
        type_id = int(row[8]) if len(row) == 12 and row[8] is not None else None
        unit_id = int(row[9]) if len(row) == 12 and row[9] is not None else None
        scale_id = int(row[10]) if len(row) == 12 and row[10] is not None else None
        code = row[11] if len(row) == 12 and isinstance(row[11], str) else ""
        return cls(
            int(row[0]), int(row[1]), int(row[2]), int(row[3]),
            int(row[4]), int(row[5]), int(row[6]), int(row[7]),
            type_id, unit_id, scale_id, code,
        )


def parse_menu_descriptors(block: int, data: bytes) -> list[MenuDescriptor]:
    """Parse a 0x502B:<block> payload (4-byte header + count records).

    Header bytes 2..3 carry the menu structure version:
    - 1 = 22-byte V1 records (includes type, unit, scale, and 5-byte ASCII code)
    - 0 or 2 = 15-byte V2 records (index/sub/len/min/max/step/rw_level only)
    """
    if len(data) < 4:
        return []
    count = int.from_bytes(data[0:2], "little")
    ver = int.from_bytes(data[2:4], "little")
    if ver == MENU_VERSION_V1:
        rec_size = 22
    elif ver in (0, MENU_VERSION_V2):
        rec_size = 15
    else:
        return []
    out: list[MenuDescriptor] = []
    for i in range(count):
        off = 4 + i * rec_size
        if off + rec_size > len(data):
            break
        if ver == MENU_VERSION_V1:
            raw_code = data[off + 17 : off + 22].split(b"\x00", 1)[0]
            code = raw_code.decode("ascii", errors="ignore").strip()
            if not all(32 <= ord(ch) < 127 for ch in code):
                code = ""
            out.append(MenuDescriptor(
                block=block,
                index=int.from_bytes(data[off + 2 : off + 4], "little"),
                sub=data[off + 12],
                data_len=data[off + 1],
                min_raw=int.from_bytes(data[off + 4 : off + 8], "little"),
                max_raw=int.from_bytes(data[off + 8 : off + 12], "little"),
                step_raw=data[off + 14],
                rw_level=0,
                type_id=data[off + 13],
                unit_id=data[off + 15],
                scale_id=data[off + 16],
                code=code,
            ))
        else:
            out.append(MenuDescriptor(
                block=block,
                index=int.from_bytes(data[off + 2 : off + 4], "little"),
                sub=data[off + 12],
                data_len=data[off + 1],
                min_raw=int.from_bytes(data[off + 4 : off + 8], "little"),
                max_raw=int.from_bytes(data[off + 8 : off + 12], "little"),
                step_raw=data[off + 13],
                rw_level=data[off + 14],
            ))
    return out


def descriptor_bounds(min_raw: int, max_raw: int, vtype: str) -> tuple[int, int] | None:
    """Decode raw 32-bit 0x502B min/max bounds for vtype, or None when absent/invalid.

    Signed 8/16-bit bounds may be zero-extended in the 32-bit slot, so sign-extend
    by wire width. Bounds are absent only when both slots equal 0xFFFFFFFF (so a
    real signed bound of -1 is preserved).
    """
    if min_raw == 0xFFFFFFFF and max_raw == 0xFFFFFFFF:
        return None
    if vtype == "i8":
        lo = min_raw & 0xFF
        hi = max_raw & 0xFF
        lo = lo - 0x100 if lo >= 0x80 else lo
        hi = hi - 0x100 if hi >= 0x80 else hi
    elif vtype == "i16":
        lo = min_raw & 0xFFFF
        hi = max_raw & 0xFFFF
        lo = lo - 0x10000 if lo >= 0x8000 else lo
        hi = hi - 0x10000 if hi >= 0x8000 else hi
    elif vtype == "i32":
        lo = min_raw - 0x100000000 if min_raw >= 0x80000000 else min_raw
        hi = max_raw - 0x100000000 if max_raw >= 0x80000000 else max_raw
    else:
        lo, hi = min_raw, max_raw
    if lo > hi:
        return None
    return lo, hi


class Reassembler:
    """Reassemble fragmented notifications and check CRC-16/MODBUS."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._expected = 0

    def reset(self) -> None:
        self._buf.clear()
        self._expected = 0

    def feed(self, pkt: bytes) -> bytes | None:
        if len(pkt) < 2:
            return None
        seg, chunk = pkt[0], pkt[1:]

        if seg == 0x00:
            self._buf = bytearray(chunk)
            self._expected = 1
            return None

        if seg < START:
            if (
                self._expected > 0
                and seg == self._expected
                and len(self._buf) + len(chunk) <= MAX_RX_FRAME_LEN
            ):
                self._buf.extend(chunk)
                self._expected += 1
            else:
                self.reset()
            return None

        if self._expected > 0:
            if len(self._buf) + len(chunk) > MAX_RX_FRAME_LEN:
                self.reset()
                return None
            self._buf.extend(chunk)
            frame = bytes(self._buf)
            self.reset()
        else:
            frame = chunk

        if len(frame) < 4 or frame[0] != CHANNEL_CAN:
            return None
        if int.from_bytes(frame[-2:], "big") != crc16_modbus(frame[:-2]):
            return None
        return frame[:-2]


def parse_single_response(body: bytes) -> SingleResponse | None:
    """Parse a single-read response (op 0x01 or 0x02)."""
    if len(body) < 11 or body[0] != CHANNEL_CAN or body[1] != FUNC_READ:
        return None
    if body[4] != 0x00 or body[5] not in (OP_READ_RESP, OP_READ_ERROR):
        return None
    op = body[5]
    data = body[11:]
    abort_code = (
        int.from_bytes(data[:4], "little") if op == OP_READ_ERROR and len(data) >= 4
        else (0 if op == OP_READ_ERROR else None)
    )
    return SingleResponse(
        op=op,
        node=body[7],
        index=int.from_bytes(body[8:10], "big"),
        sub=body[10],
        data=data,
        abort_code=abort_code,
    )


def parse_get_list_response(
    body: bytes,
    requested: set[tuple[int, int, int]] | None = None,
) -> tuple[dict[tuple[int, int, int], bytes], dict[tuple[int, int, int], int]] | None:
    """Parse a GetListResponse (op 0x09) into (values, aborts) keyed by (node, index, sub)."""
    if len(body) < 8 or body[0] != CHANNEL_CAN or body[1] != FUNC_READ:
        return None
    if body[4] != 0x00 or body[5] != OP_GET_LIST_RESP:
        return None

    count = body[7]
    offset = 8
    total = len(body)
    values: dict[tuple[int, int, int], bytes] = {}
    aborts: dict[tuple[int, int, int], int] = {}

    for i in range(count):
        if offset + 8 > total:
            break
        status = body[offset]
        node = body[offset + 1]
        index = int.from_bytes(body[offset + 2 : offset + 4], "big")
        sub = body[offset + 4]
        data_len = int.from_bytes(body[offset + 6 : offset + 8], "big")
        offset += 8
        key = (node, index, sub)

        if status == OP_READ_RESP:
            if offset + data_len > total:
                break
            values[key] = body[offset : offset + data_len]
            offset += data_len
            continue

        # Some firmware revisions set data_len=0 on NegAck while still appending the 4-byte abort code.
        step_len = data_len
        has_abort = data_len >= 4 and offset + 4 <= total
        if data_len != 4 and offset + 4 <= total:
            if i + 1 == count and offset + 4 == total:
                step_len = 4
                has_abort = True
            elif i + 1 < count and offset + 4 + 8 <= total:
                nxt = body[offset + 4 : offset + 12]
                nxt_key = (nxt[1], int.from_bytes(nxt[2:4], "big"), nxt[4])
                if nxt[0] in (OP_READ_RESP, OP_READ_ERROR) and nxt[5] == 0x00 and (
                    requested is None or nxt_key in requested
                ):
                    step_len = 4
                    has_abort = True

        if offset + step_len > total:
            break
        aborts[key] = int.from_bytes(body[offset : offset + 4], "little") if has_abort else 0
        offset += step_len

        if i + 1 < count and offset + 8 <= total:
            if body[offset] not in (OP_READ_RESP, OP_READ_ERROR) or body[offset + 5] != 0x00:
                break

    return values, aborts


def int16_at(data: bytes, off: int) -> int | None:
    """Signed int16 LE at offset; None for 'sensor not present'."""
    if len(data) < off + 2:
        return None
    raw = int.from_bytes(data[off:off + 2], "little", signed=True)
    return None if raw == -32768 else raw


def uint32(data: bytes) -> int | None:
    """Unsigned int32 LE counter; None for sentinels."""
    if not data or len(data) != 4 or data[2:4] == b"\x02\x06":
        return None
    raw = int.from_bytes(data, "little")
    return None if raw in (0xFFFFFFFF, 0x7FFFFFFF, 0x80000000) else raw


if __name__ == "__main__":
    assert build_read(0x501D, 0, 1).hex() == "ff0102000000000001501d006fab"
    assert tea(bytes.fromhex("34294c40088aea6b"), "big").hex() == "ac7fe88bd97bf669"
    assert preauth_reply(bytes.fromhex("002e27e193d9030e")).hex() == "040400dcb8fc60cb65"
    print("protocol self-test OK")
