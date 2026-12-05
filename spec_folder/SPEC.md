# Remeha BLE connector - spec

Reads live heat-pump data over BLE across Remeha / BDR Thermea onboard Bluetooth
modules (`EHC-07`, `EHC-12`, `EHC-15`, `EHC-16`, `CU-*`). Scan by name prefix
(`EHC-*` / `CU-*`) or manufacturer ID `0x4442` (`"BDR"`).

Flow: scan -> connect -> bond (PIN) -> enable notify -> pre-auth -> STL session
-> read objects (`0x00` single or `0x08` GetList). All plaintext after the handshakes.

## GATT UUIDs
- REQ (write WITH response):   `496b1b03-cebc-4d59-9c32-14ea88c266f9`
- RSP (notify, STL responses): `ab9af948-fb86-492d-820d-bdea2dcb7ecf`
- PRE_TRIGGER (write):         `94e54dc4-f69a-4c0c-8a6f-cc8f3135c665`
- PRE_CHAL (notify):           `69092300-a182-4fea-803b-24ada406da8a`
- PRE_RESP (write):            `f1ca5aeb-02cd-44a8-972b-44b6e7250d0b`
- PRE_ACK (notify):            `e2c47825-6dff-4d79-b74a-5bdc4f4661cf`

MTU=23 (<=20B per write/notify). Bond = 6-digit PIN on sticker.

## TEA cipher (both handshakes; 8 bytes -> 8 bytes, no key)
K=0x15EFA43F, DELTA=0x9E3779B9, LEVEL=4. All math uint32 (`& 0xFFFFFFFF`), `>>` logical.
```
tea(c8, endian):
  v0=u32(c8[0:4],endian); v1=u32(c8[4:8],endian)
  a=b=LEVEL; s=DELTA; L=LEVEL
  repeat 32:
    a=(a+((K+((b<<4)&M))^(v0+(b>>5))^(b+s)))&M
    b=(b+((v1+((a<<4)&M))^(s+a)^(L+(a>>5))))&M
    s=(s+DELTA)&M
  return u32bytes(a,endian)+u32bytes(b,endian)
```
Test: `tea("34294c40088aea6b", big) == "ac7fe88bd97bf669"`.

## Framing & CRC-16/MODBUS
Inner frame: `[0x01] + payload + [crc_hi, crc_lo]`, CRC-16/MODBUS (`init=0xFFFF`,
`poly=0xA001`) over `[0x01] + payload`, big-endian.

Segmentation (TX and RX): chunks of <=19B prefixed with `0x00, 0x01, ...` and
`0xFF` for the last (or only) chunk. Reassembly concatenates `pkt[1:]` of every
chunk including the final `0xFF` chunk, checks `frame[0] == 0x01` and the CRC.

## Handshakes (once per connection, in order)
Pre-auth: write `[]` -> PRE_TRIGGER; get 8B chal on PRE_CHAL;
  write `04` + `tea(chal, little)` -> PRE_RESP; get `01` on PRE_ACK.
STL: write `ff0102010002000323d6` -> REQ; get notif on RSP, `chal = notif[8:16]`;
  write `FF` + `01020100020203` + `FF04` + `tea(chal, big)` + crc -> REQ; get ack;
  write `ff01020100000003ff582a00e544` -> REQ; get ack.

## Reading objects
- Single read (`0x00` -> `0x01` ok / `0x02` SDO abort):
  req body:  `01 02 00 00 00 00 00 <node> <idx_hi> <idx_lo> <sub>`
  resp body: `01 02 <minor> 00 00 <op> <res> <node> <idx_hi> <idx_lo> <sub> <data...>`
  On `op == 0x02`, `<data[0:4]>` is a 4B LE SDO abort code (e.g. `0x06020000`).
- Bulk GetList (`0x08` -> `0x09`):
  req body:  `01 02 00 00 00 08 00 <count>` + `count` x `[0x00, node, idx_hi, idx_lo, sub]`
  resp body: `01 02 <minor> 00 00 09 <res> <count>` + `count` entries:
  `[status:1][node:1][idx_hi:1][idx_lo:1][sub:1][0x00:1][len_hi:1][len_lo:1][data:len]`
  `status == 0x01` is data; `status == 0x02` is a 4B LE SDO abort.

## Model notes
- `0x300F:0` returns the controller name as ASCII (e.g. `"EHC-07"`, `"EHC-16"`).
- `0x501D:0` (`varApTrendingString`) has different layouts per model (84B on EHC-07,
  122B on EHC-16). Read standard CANopen indices instead (see `client.py` / `catalog.py`).
- Sentinels: `0xFF` (u8), `-128` (i8), `0xFFFF` (u16), `-32768` (i16), `0xFFFFFFFF` (u32).
