"""Writable settings, only active when the user allows writing.

No Home Assistant imports. Indices, types and gains from the Remeha parameter codebook
(github.com/mcc-tweakers/esphome-remeha-confida, data/Remeha_parametercodeboek.xlsx);
ranges from the device's own menu description (0x502B) on an EHC-16.
Zone parameters are arrays: zone CIRCA (and the DHW zone) is subindex 1, node 1.
Every curated control below was read live on an EHC-16 and accepted a no-op write
(the current value written back, op 0x05, unchanged read-back).
Write: op 0x04 -> 0x05 accepted / 0x06 + SDO abort (see protocol.build_write).

Levels: "simple" controls are shown in Simple mode, "tuner" ones from Tuner mode on.
Advanced mode lets the user tick any curated control plus the generated ones in
menu_controls.py.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .catalog import Extra

LEVEL_SIMPLE = "simple"
LEVEL_TUNER = "tuner"

# vtype -> (read type for catalog.decode_raw, raw size in bytes)
_VTYPES = {
    "u8": ("u8", 1),
    "i8": ("i8", 1),
    "u16": ("u16", 2),
    "i16": ("i16", 2),
    "u32": ("u32", 4),
    "i32": ("i32", 4),
    "enum": ("enum", 1),
    "switch": ("enum", 1),   # 1-byte on/off (OffOn enum), shown as a switch
    "time10": ("u8", 1),     # time of day in 10-minute steps (0..143)
}


@dataclass(frozen=True)
class Control:
    key: str
    name: str
    name_nl: str
    code: str
    index: int
    sub: int
    vtype: str            # u8 | u16 | i16 | enum | switch | time10
    scale: float = 1      # raw = value * scale
    unit: str | None = None
    min: float = 0
    max: float = 0
    step: float = 1
    options: dict[int, str] | None = None  # enum: raw -> option key
    config: bool = False  # entity_category config
    level: str = LEVEL_TUNER
    on_value: int = 1     # switch: raw value written for "on"
    generated: bool = False  # from the device menu (Advanced only, name not in translations)
    raw_size: int | None = None  # override wire width (e.g. 2-byte enums from 0x502B)

    @property
    def platform(self) -> str:
        if self.vtype == "enum":
            return "select"
        if self.vtype == "switch":
            return "switch"
        if self.vtype == "time10":
            return "time"
        return "number"

    @property
    def label(self) -> str:
        return f"{self.name} ({self.code})" if self.code else self.name

    def as_extra(self) -> Extra:
        """Read descriptor, so the coordinator reads the current value with the sensors."""
        rtype = _VTYPES[self.vtype][0]
        return Extra(
            self.key, self.name, self.name_nl, self.code, self.index, self.sub,
            rtype, self.scale if rtype != "enum" else 1, self.unit, None, None,
            enum_map=self.options if self.vtype == "enum" else None,
        )

    def encode(self, value: float | str | bool | dt.time) -> bytes:
        """Value (number, option key, bool or time) -> raw little-endian bytes."""
        size = self.raw_size or _VTYPES[self.vtype][1]
        if self.vtype == "enum":
            assert self.options is not None
            raw = next((k for k, v in self.options.items() if v == value), None)
            if raw is None:
                raise ValueError(f"{self.code}: unknown option {value!r}")
        elif self.vtype == "switch":
            raw = self.on_value if value else 0
        elif self.vtype == "time10":
            if not isinstance(value, dt.time):
                raise ValueError(f"{self.code}: expected a time, got {value!r}")
            if value.minute % 10 or value.second:
                raise ValueError(f"{self.code}: time must be in 10-minute steps")
            raw = value.hour * 6 + value.minute // 10
            lo = int(self.min)
            hi = int(self.max) if (self.min or self.max or self.generated) else 143
            step = max(int(self.step), 1)
            if not lo <= raw <= hi:
                raise ValueError(
                    f"{self.code}: {value:%H:%M} outside "
                    f"{lo // 6:02d}:{(lo % 6) * 10:02d}..{hi // 6:02d}:{(hi % 6) * 10:02d}"
                )
            if (raw - lo) % step:
                raise ValueError(
                    f"{self.code}: {value:%H:%M} must be in {step * 10}-minute steps "
                    f"from {lo // 6:02d}:{(lo % 6) * 10:02d}"
                )
        else:
            v = float(value)
            if not self.min <= v <= self.max:
                raise ValueError(f"{self.code}: {v} outside {self.min}..{self.max}")
            raw = round(v * self.scale)
        signed = self.vtype in ("i8", "i16", "i32")
        try:
            return int(raw).to_bytes(size, "little", signed=signed)
        except OverflowError as err:
            raise ValueError(f"{self.code}: raw value {raw} does not fit {size}B") from err


def time10_to_time(raw: int | float | None) -> dt.time | None:
    """0..143 (10-minute steps since midnight) -> time."""
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or not 0 <= raw <= 143:
        return None
    raw = int(raw)
    return dt.time(raw // 6, (raw % 6) * 10)


ZONE_MODE = {0: "scheduling", 1: "manual", 2: "antifrost", 3: "temporary"}
DHW_MODE = {0: "scheduling", 1: "manual", 2: "off"}
DHW_BOOST = {0: "heat_pump_only", 1: "heat_pump_and_backup"}
TIME_PROGRAM = {0: "program_1", 1: "program_2", 2: "program_3"}
SILENT_LEVEL = {0: "off", 1: "level_1", 2: "level_2"}

S, T = LEVEL_SIMPLE, LEVEL_TUNER

CONTROLS: tuple[Control, ...] = (
    # --- Simple ---
    Control("set_zone_mode", "Zone mode", "Zonemodus", "CP320",
            0x341F, 1, "enum", options=ZONE_MODE, level=S),
    Control("set_manual_room_setpoint", "Manual room setpoint", "Handmatige kamertemperatuur",
            "CP200", 0x3413, 1, "u16", 10, "°C", 5, 30, 0.5, level=S),
    Control("set_temporary_room_setpoint", "Temporary room setpoint",
            "Tijdelijke kamertemperatuur", "CP510", 0x3451, 1, "u16", 10, "°C", 5, 30, 0.5,
            level=S),
    Control("set_dhw_comfort_setpoint", "Hot water comfort setpoint",
            "Warmwater comforttemperatuur", "DP070", 0x3654, 1, "u16", 100, "°C", 40, 65, 0.5,
            level=S),
    Control("set_dhw_eco_setpoint", "Hot water eco setpoint", "Warmwater eco-temperatuur",
            "DP080", 0x3655, 1, "u16", 100, "°C", 10, 60, 0.5, level=S),
    Control("set_dhw_enabled", "Hot water", "Warm water", "AP017",
            0x3013, 0, "switch", level=S),
    Control("set_silent_mode", "Silent mode", "Stille modus", "HP058",
            0x233A, 0, "switch", level=S),
    # --- Tuner: controls ---
    Control("set_dhw_mode", "Hot water mode", "Warmwatermodus", "DP200",
            0x3661, 1, "enum", options=DHW_MODE),
    Control("set_dhw_boost", "Hot water ECO / Comfort", "Warm water ECO / Comfort", "DP051",
            0x3634, 0, "enum", options=DHW_BOOST),
    Control("set_ch_time_program", "Heating time program", "Klokprogramma verwarming", "CP570",
            0x3458, 1, "enum", options=TIME_PROGRAM),
    Control("set_dhw_time_program", "Hot water time program", "Klokprogramma warm water",
            "DP060", 0x3653, 1, "enum", options=TIME_PROGRAM),
    Control("set_silent_level", "Silent mode level", "Niveau stille modus", "HP058",
            0x233A, 0, "enum", options=SILENT_LEVEL),
    Control("set_silent_start", "Silent mode start", "Start stille modus", "HP094",
            0x235E, 0, "time10", min=0, max=143, step=1),
    Control("set_silent_end", "Silent mode end", "Einde stille modus", "HP095",
            0x235F, 0, "time10", min=0, max=143, step=1),
    Control("set_summer_winter_threshold", "Summer/winter threshold", "Zomer/winter-grens",
            "AP073", 0x303A, 0, "u16", 100, "°C", 10, 30.5, 0.5),
    Control("set_forced_summer", "Forced summer mode", "Geforceerde zomermodus", "AP074",
            0x303B, 0, "switch"),
    # --- Tuner: configuration ---
    Control("set_heating_curve_slope", "Heating curve slope", "Stooklijn helling", "CP230",
            0x3416, 1, "u8", 10, None, 0.1, 4.0, 0.1, config=True),
    Control("set_heating_curve_base", "Heating curve base point", "Stooklijn voetpunt",
            "CP210", 0x3414, 1, "u16", 10, "°C", 15, 90, 0.5, config=True),
    Control("set_dhw_hysteresis", "Hot water hysteresis", "Hysterese warm water", "DP120",
            0x3659, 1, "u16", 100, "°C", 2, 40, 1, config=True),
    Control("set_dhw_max_run", "Max hot water run time", "Max. duur warmwaterproductie",
            "DP047", 0x3630, 0, "u8", 1, "h", 1, 10, 1, config=True),
    Control("set_dhw_min_ch_time", "Min. heating time between hot water runs",
            "Min. verwarmingsduur tussen warmwaterruns", "DP048",
            0x3631, 0, "u8", 1, "h", 0, 10, 1, config=True),
    Control("set_bivalent_temperature", "Bivalent temperature", "Bivalente temperatuur",
            "HP000", 0x2300, 0, "i16", 100, "°C", -10, 20, 0.5, config=True),
    Control("set_neutral_band", "Neutral band summer/winter", "Neutrale band zomer/winter",
            "AP075", 0x303C, 0, "u16", 100, "°C", 0, 20, 0.5, config=True),
)

CONTROLS_BY_KEY = {c.key: c for c in CONTROLS}
SIMPLE_CONTROL_KEYS = [c.key for c in CONTROLS if c.level == LEVEL_SIMPLE]
TUNER_CONTROL_KEYS = [c.key for c in CONTROLS]

# --- Thermostat (climate entity, zone CIRCA) -------------------------------------
# Shown on every level once "Allow writing settings" is on. These controls are written
# only by the thermostat itself. CP140 and AP015 were NOT write-tested live (no cooling here).
COOLING_CONFIG = {0: "off", 1: "active", 2: "free"}

CLIMATE_CONTROLS: tuple[Control, ...] = (
    CONTROLS_BY_KEY["set_zone_mode"],
    CONTROLS_BY_KEY["set_manual_room_setpoint"],
    CONTROLS_BY_KEY["set_temporary_room_setpoint"],
    Control("set_cooling_room_setpoint", "Cooling room setpoint", "Koelsetpunt kamer",
            "CP140", 0x3412, 1, "u16", 10, "°C", 20, 30, 0.5),
    Control("set_forced_cooling", "Forced cooling", "Geforceerd koelen", "AP015",
            0x3011, 0, "switch"),
)
CLIMATE_CONTROLS_BY_KEY = {c.key: c for c in CLIMATE_CONTROLS}

# Extra values the thermostat needs (keys shared with catalog.py where they exist).
# AP028 (0x301E:0, parApCooling) tells whether cooling is installed/enabled:
# 0 = off, 1 = active cooling, 2 = free cooling. EHC-16 without cooling reads 0.
CLIMATE_EXTRAS: tuple[Extra, ...] = (
    Extra("cooling_config", "Cooling", "Koelen", "AP028", 0x301E, 0, "enum", 1, None,
          "enum", None, enum_map=COOLING_CONFIG),
    CLIMATE_CONTROLS_BY_KEY["set_forced_cooling"].as_extra(),
)
