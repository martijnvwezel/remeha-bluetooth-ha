"""Turn live 0x502B menu descriptors into Extra and Control objects.

Matches descriptors against the integration's existing definitions
(menu_controls.py and controls.py) and, for any remaining entries on V1
controllers (22-byte descriptors), uses the code, data type, unit, and scale
embedded directly in the device's own 0x502B response.

No Home Assistant imports: usable from coordinator, options flow, and tests.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from . import protocol as P
from .catalog import Extra, extras_for_model
from .client import CORE_POINTS
from .controls import CONTROLS, CONTROLS_BY_KEY, Control
from .menu_controls import MENU_CONTROLS

# Blocks in 0x502B: 1..5 Parameters, 6..10 Signals, 11..15 Counters.
# Level 5 (5, 10, 15) is omitted (requires level-5 auth).
PARAM_BLOCKS = frozenset({1, 2, 3, 4})
SIGNAL_BLOCKS = frozenset({6, 7, 8, 9})
COUNTER_BLOCKS = frozenset({11, 12, 13, 14})
ALLOWED_BLOCKS = PARAM_BLOCKS | SIGNAL_BLOCKS | COUNTER_BLOCKS

# V1 (22-byte) 0x502B CANopen data type ID (byte 13) -> scalar vtype.
_V1_TYPE_MAP: dict[int, str] = {
    0x02: "i8",
    0x03: "i16",
    0x04: "i32",
    0x05: "u8",
    0x06: "u16",
    0x07: "u32",
}
_V1_TYPE_OCTET_STRING = 0x0A
_TOD_WIRE_LEN = 6

# V1 (22-byte) 0x502B scale code (byte 16) -> multiplier (value = raw * gain).
_V1_GAIN_MAP: dict[int, int | float] = {
    0x00: 0.001,
    0x01: 0.01,
    0x02: 0.1,
    0x03: 1,
    0x07: 2,
}

# V1 (22-byte) 0x502B unit code (byte 15) -> raw unit string.
_V1_UNIT_MAP: dict[int, str | None] = {
    0x00: None,
    0x01: "°C",
    0x02: "°C/s",
    0x03: "s",
    0x04: "min",
    0x05: "h",
    0x06: "d",
    0x08: "bar",
    0x09: "rpm",
    0x0D: "L/min",
    0x0E: "%",
    0x12: "µA",
    0x13: "kW",
    0x14: "V",
    0x15: "Wh",
    0x18: "kWh",
    0x19: "HoursMinutes",
    0x21: "A",
}

# Exact Raw = Value * scale multipliers and their inverses.
_GAIN_TO_SCALE: dict[int | float, int | float] = {
    0.001: 1000,
    0.01: 100,
    0.1: 10,
    0.25: 4,
    1: 1,
    2: 0.5,
    8: 0.125,
    10: 0.1,
    100: 0.01,
}
_SCALE_TO_GAIN: dict[int | float, int | float] = {
    scale: gain for gain, scale in _GAIN_TO_SCALE.items()
}

# Raw wire width in bytes and (full_min, full_max, safe_min, safe_max).
# Full bounds allow firmware-advertised limits like 255 or 65535; safe bounds
# are used only when 0x502B omits explicit min/max (both slots 0xFFFFFFFF).
_INT_SPEC: dict[str, tuple[int, int, int, int, int]] = {
    "u8": (1, 0, 0xFF, 0, 0xFE),
    "i8": (1, -0x80, 0x7F, -0x7F, 0x7F),
    "u16": (2, 0, 0xFFFF, 0, 0xFFFE),
    "i16": (2, -0x8000, 0x7FFF, -0x7FFF, 0x7FFF),
    "u32": (4, 0, 0xFFFFFFFF, 0, 0xFFFFFFFE),
    "i32": (4, -0x80000000, 0x7FFFFFFF, -0x7FFFFFFF, 0x7FFFFFFF),
}

# Unit string -> (Home Assistant native unit, SensorDeviceClass value or None).
# Only units valid for the paired HA device class are mapped.
_UNIT_MAP: dict[str, tuple[str | None, str | None]] = {
    "°C": ("°C", "temperature"),
    "K": ("K", None),
    "kWh": ("kWh", "energy"),
    "Wh": ("Wh", "energy"),
    "kW": ("kW", "power"),
    "W": ("W", "power"),
    "bar": ("bar", "pressure"),
    "kPa": ("kPa", "pressure"),
    "Pa": ("Pa", "pressure"),
    "l/m": ("L/min", "volume_flow_rate"),
    "L/min": ("L/min", "volume_flow_rate"),
    "l": ("L", "volume"),
    "L": ("L", "volume"),
    "Rpm": ("rpm", None),
    "rpm": ("rpm", None),
    "Hz": ("Hz", "frequency"),
    "A": ("A", "current"),
    "µA": ("µA", None),
    "V": ("V", "voltage"),
    "Hours": ("h", "duration"),
    "h": ("h", "duration"),
    "Min": ("min", "duration"),
    "min": ("min", "duration"),
    "Sec": ("s", "duration"),
    "s": ("s", "duration"),
    "mSec": ("ms", "duration"),
    "ms": ("ms", "duration"),
    "Days": ("d", "duration"),
    "d": ("d", "duration"),
    "%": ("%", None),
    "ppm": ("ppm", None),
    "Var": ("var", None),
    "HoursMinutes": (None, None),
}

_MAX_STATE_LEN = 255
_MEASUREMENT_ONLY_CLASSES = frozenset({
    "temperature", "power", "pressure", "current", "voltage", "frequency", "volume_flow_rate",
})
_TOTAL_ONLY_CLASSES = frozenset({"energy", "volume"})

_MENU_BY_OBJ: dict[tuple[int, int], Control] = {
    (c.index, c.sub): c for c in MENU_CONTROLS
}


def _build_curated_ctl_map() -> dict[tuple[int, int], Control]:
    out: dict[tuple[int, int], Control] = {}
    for ctl in CONTROLS:
        obj = (ctl.index, ctl.sub)
        # Prefer richer enum definition over switch when two controls share an object (e.g. HP058).
        if obj not in out or out[obj].vtype == "switch":
            out[obj] = ctl
    return out


_CURATED_CTL_BY_OBJ = _build_curated_ctl_map()


@dataclass(frozen=True)
class _Resolved:
    code: str
    name_en: str
    name_nl: str
    kind: str  # "P" | "S" | "C"
    dtype: str
    gain: int | float
    scale: int | float
    raw_unit: str | None
    options: dict[int, str] | None = None
    fallback_bounds: tuple[float, float] | None = None


def normalize_unit(unit: str | None) -> tuple[str | None, str | None]:
    """Return (ha_unit, sensor_device_class) for a unit string."""
    if not unit:
        return None, None
    mapped = _UNIT_MAP.get(unit)
    return mapped if mapped is not None else (unit, None)


def format_generated_label(code: str, name: str, index: int) -> str:
    """Format a generated (Advanced) entity name or dropdown label."""
    if code and name:
        return f"{code} {name}"
    if code:
        return code
    return f"{name} (0x{index:04X})" if name else f"0x{index:04X}"


def _scale_for_gain(gain: int | float) -> int | float:
    return _GAIN_TO_SCALE.get(gain, 1 / gain)


def _gain_for_scale(scale: int | float) -> int | float:
    return _SCALE_TO_GAIN.get(scale, 1 / scale)


def _precision_for_gain(gain: int | float) -> int:
    if gain >= 1:
        return 0
    if gain >= 0.1:
        return 1
    if gain >= 0.01:
        return 2
    return 3


def _scaled_bound(raw: int, gain: int | float) -> float:
    return float(raw * gain) if isinstance(gain, int) else round(raw * gain, 6)


def _block_kind(block: int) -> str:
    if block in PARAM_BLOCKS:
        return "P"
    if block in SIGNAL_BLOCKS:
        return "S"
    return "C"


def _filter_options(
    options: dict[int, str] | None,
    bounds: tuple[int, int] | None = None,
) -> dict[int, str] | None:
    if not options:
        return None
    items = list(options.items())
    if bounds is not None:
        lo, hi = bounds
        items = [(k, v) for k, v in items if lo <= k <= hi]
    return {k: v[:_MAX_STATE_LEN] for k, v in items} or None


def _resolve_from_control(desc: P.MenuDescriptor, ctl: Control) -> _Resolved:
    code = desc.code or ctl.code
    kind = _block_kind(desc.block)
    if ctl.vtype == "switch":
        return _Resolved(
            code, ctl.name, ctl.name_nl, kind, "enum", 1, 1, None,
            options={0: "off", ctl.on_value: "on"},
        )
    if ctl.vtype == "time10":
        return _Resolved(code, ctl.name, ctl.name_nl, kind, "time10", 1, 1, None)
    if ctl.vtype == "enum":
        return _Resolved(
            code, ctl.name, ctl.name_nl, kind, "enum", 1, 1, None,
            options=ctl.options,
        )
    gain = _gain_for_scale(ctl.scale)
    fallback = (ctl.min, ctl.max) if ctl.min < ctl.max else None
    return _Resolved(
        code, ctl.name, ctl.name_nl, kind, ctl.vtype, gain, ctl.scale, ctl.unit,
        fallback_bounds=fallback,
    )


def _resolve_from_v1(desc: P.MenuDescriptor) -> _Resolved | None:
    if desc.type_id is None:
        return None
    kind = _block_kind(desc.block)
    if desc.type_id == _V1_TYPE_OCTET_STRING:
        if desc.data_len == _TOD_WIRE_LEN:
            dtype = "tod"
        elif desc.data_len > _TOD_WIRE_LEN:
            dtype = "str"
        else:
            return None
        return _Resolved(desc.code, "", "", kind, dtype, 1, 1, None)
    dtype = _V1_TYPE_MAP.get(desc.type_id)
    if dtype is None:
        return None
    width = _INT_SPEC[dtype][0]
    if desc.data_len not in (0, width):
        return None
    gain = _V1_GAIN_MAP.get(desc.scale_id) if desc.scale_id is not None else None
    if gain is None:
        return None
    raw_unit = _V1_UNIT_MAP.get(desc.unit_id) if desc.unit_id is not None else None
    return _Resolved(
        desc.code, "", "", kind, dtype, gain, _scale_for_gain(gain), raw_unit,
    )


def _matches_wire_width(dtype: str, data_len: int) -> bool:
    if data_len == 0:
        return True
    if dtype in _INT_SPEC:
        return data_len == _INT_SPEC[dtype][0]
    if dtype == "enum":
        return data_len in (1, 2)
    if dtype == "time10":
        return data_len == 1
    return True


def _resolve_descriptor(desc: P.MenuDescriptor) -> _Resolved | None:
    obj = (desc.index, desc.sub)
    ctl = _MENU_BY_OBJ.get(obj) or _CURATED_CTL_BY_OBJ.get(obj)
    if ctl is not None:
        resolved = _resolve_from_control(desc, ctl)
        return resolved if _matches_wire_width(resolved.dtype, desc.data_len) else None
    return _resolve_from_v1(desc)


def _core_objects() -> set[tuple[int, int]]:
    objs: set[tuple[int, int]] = set()
    for _key, idx, sub, _vt, _sc, fb in CORE_POINTS:
        objs.add((idx, sub))
        if fb is not None:
            objs.add((fb[0], fb[1]))
    return objs


def _curated_read_objects(model: str | None) -> set[tuple[int, int]]:
    objs = _core_objects()
    for extra in extras_for_model(model):
        objs.add((extra.index, extra.sub))
        if extra.fallback is not None:
            objs.add((extra.fallback[0], extra.fallback[1]))
    return objs


def _is_time10(dtype: str, raw_unit: str | None, bounds: tuple[int, int] | None) -> bool:
    if dtype == "time10":
        return True
    if dtype != "u8" or raw_unit != "HoursMinutes":
        return False
    return bounds is None or (bounds[0] >= 0 and bounds[1] <= 143)


def _sort_key_extra(extra: Extra) -> tuple[bool, str, int, int]:
    return (not extra.code, extra.code, extra.index, extra.sub)


def _sort_key_control(control: Control) -> tuple[bool, str, int, int]:
    return (not control.code, control.code, control.index, control.sub)


def build_discovered_menu(
    descriptors: Iterable[P.MenuDescriptor],
    *,
    model: str | None = None,
    lang: str = "en",
) -> tuple[tuple[Extra, ...], tuple[Control, ...]]:
    """Convert raw 0x502B descriptors into read-only Extras and writable Controls.

    - Read-only keys use `r_{index:04x}_{sub}` (Parameters, Signals, Counters;
      0x502B min/max bounds are NEVER applied to incoming reads).
    - Writable keys use `m_{index:04x}_{sub}` (Parameters in blocks 1..4 with
      0x2000 <= index < 0x4000, matching existing menu_controls.py keys).
    - Already-curated objects in CORE_POINTS / catalog.py / controls.py are not
      duplicated in the corresponding section.
    - Existing menu_controls.py and controls.py supply names and enum labels;
      remaining V1 descriptors use the code, type, unit, and scale returned
      directly by the heat pump. Live min/max/step always come from 0x502B.
    """
    del lang  # kept for caller compatibility; entity/config_flow select name vs name_nl
    valid: list[tuple[P.MenuDescriptor, _Resolved]] = []
    seen_objs: set[tuple[int, int]] = set()
    code_counts: Counter[tuple[int, str]] = Counter()
    for desc in descriptors:
        if desc.block not in ALLOWED_BLOCKS:
            continue
        obj = (desc.index, desc.sub)
        if obj in seen_objs:
            continue
        resolved = _resolve_descriptor(desc)
        if resolved is None:
            continue
        seen_objs.add(obj)
        valid.append((desc, resolved))
        code_counts[(desc.index, resolved.code)] += 1

    skip_read = _curated_read_objects(model)
    skip_write = {(c.index, c.sub) for c in CONTROLS_BY_KEY.values()}

    extras: list[Extra] = []
    controls: list[Control] = []

    for desc, res in valid:
        name_en, name_nl = res.name_en, res.name_nl
        if code_counts[(desc.index, res.code)] > 1:
            suffix = f"({desc.sub})" if (res.code or name_en) else f"sub {desc.sub}"
            name_en = f"{name_en} {suffix}".strip()
            name_nl = f"{name_nl} {suffix}".strip()

        obj = (desc.index, desc.sub)
        bounds = P.descriptor_bounds(desc.min_raw, desc.max_raw, res.dtype)
        ha_unit, dev_class = normalize_unit(res.raw_unit)

        # --- Read-only sensor (Parameters, Signals, Counters) ---
        if obj not in skip_read:
            if _is_time10(res.dtype, res.raw_unit, bounds):
                extras.append(Extra(
                    f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                    desc.index, desc.sub, "time10", 1, None, None, None, None,
                    diagnostic=(res.kind == "P"), generated=True,
                ))
            elif res.dtype == "enum":
                emap = _filter_options(res.options)  # unfiltered for reads
                if emap is not None:
                    extras.append(Extra(
                        f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                        desc.index, desc.sub, "enum", 1, None, "enum", None, None,
                        diagnostic=(res.kind == "P"), enum_map=emap, generated=True,
                    ))
                else:
                    fallback_vt = "u16" if desc.data_len == 2 else "u8"
                    extras.append(Extra(
                        f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                        desc.index, desc.sub, fallback_vt, 1, None, None, None, 0,
                        diagnostic=(res.kind == "P"), generated=True,
                    ))
            elif res.dtype == "tod":
                extras.append(Extra(
                    f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                    desc.index, desc.sub, "tod", 1, None, "timestamp", None, None,
                    diagnostic=(res.kind == "P"), generated=True,
                ))
            elif res.dtype == "str":
                extras.append(Extra(
                    f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                    desc.index, desc.sub, "str", 1, None, None, None, None,
                    diagnostic=True, generated=True,
                ))
            elif res.dtype in _INT_SPEC:
                if res.kind == "C" and dev_class not in _MEASUREMENT_ONLY_CLASSES:
                    state_class = "total_increasing"
                elif res.kind == "S" and dev_class not in _TOTAL_ONLY_CLASSES:
                    state_class = "measurement"
                else:
                    state_class = None
                extras.append(Extra(
                    f"r_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                    desc.index, desc.sub, res.dtype, res.scale, ha_unit, dev_class,
                    state_class, _precision_for_gain(res.gain),
                    diagnostic=(res.kind == "P"), generated=True,
                ))

        # --- Writable control (Parameters in 0x2000..0x3FFF, blocks 1..4) ---
        if (
            desc.block not in PARAM_BLOCKS
            or not (0x2000 <= desc.index < 0x4000)
            or res.kind != "P"
            or obj in skip_write
        ):
            continue

        if _is_time10(res.dtype, res.raw_unit, bounds) and desc.data_len in (0, 1):
            if bounds is not None:
                lo = max(0, bounds[0])
                hi = min(143, bounds[1])
                if lo > hi:
                    lo, hi = 0, 143
            else:
                lo, hi = 0, 143
            step = max(desc.step_raw, 1)
            controls.append(Control(
                f"m_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                desc.index, desc.sub, "time10", 1, None, lo, hi, step,
                config=True, level="advanced", generated=True,
            ))
        elif res.dtype == "enum" and desc.data_len in (0, 1, 2):
            opts = _filter_options(res.options, bounds)
            if opts:
                controls.append(Control(
                    f"m_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                    desc.index, desc.sub, "enum", 1, None, 0, 0, 1,
                    options=opts, config=True, level="advanced", generated=True,
                    raw_size=desc.data_len if desc.data_len in (1, 2) else None,
                ))
        elif res.dtype in _INT_SPEC:
            width, full_lo, full_hi, safe_lo, safe_hi = _INT_SPEC[res.dtype]
            if desc.data_len not in (0, width):
                continue
            if bounds is not None:
                lo = max(full_lo, bounds[0])
                hi = min(full_hi, bounds[1])
                if lo <= hi:
                    lo_val = _scaled_bound(lo, res.gain)
                    hi_val = _scaled_bound(hi, res.gain)
                elif res.fallback_bounds is not None:
                    lo_val, hi_val = res.fallback_bounds
                else:
                    lo_val = _scaled_bound(safe_lo, res.gain)
                    hi_val = _scaled_bound(safe_hi, res.gain)
            elif res.fallback_bounds is not None:
                lo_val, hi_val = res.fallback_bounds
            else:
                lo_val = _scaled_bound(safe_lo, res.gain)
                hi_val = _scaled_bound(safe_hi, res.gain)
            controls.append(Control(
                f"m_{desc.index:04x}_{desc.sub}", name_en, name_nl, res.code,
                desc.index, desc.sub, res.dtype, res.scale, ha_unit,
                lo_val, hi_val,
                _scaled_bound(max(desc.step_raw, 1), res.gain),
                config=True, level="advanced", generated=True,
            ))

    extras.sort(key=_sort_key_extra)
    controls.sort(key=_sort_key_control)
    return tuple(extras), tuple(controls)
