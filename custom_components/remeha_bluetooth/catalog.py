"""Optional datapoints the user can switch on (Advanced mode).

No Home Assistant imports: also used by tools/try_client.py.
Uses CANopen object indices with per-model fallbacks so values decode
across Confida (EHC-16) and Elga Ace (EHC-07/12/15) controllers.
"""

from __future__ import annotations

from dataclasses import dataclass

from .protocol import uint32
from .status import (
    HEATING_MODE,
    SEASON_MODE,
    THREE_WAY_VALVE,
    ZONE_ACTIVITY,
    ZONE_MODE,
)

MONITOR_BLOCK = 0x501D


@dataclass(frozen=True)
class Extra:
    key: str
    name: str          # English entity name
    name_nl: str       # Dutch entity name
    code: str          # Remeha parameter code shown in the app ("" if none)
    index: int         # CANopen object index
    sub: int = 0
    vtype: str = "i16"  # i16 | u16 | i8 | u8 | u32 | i32 | bool | enum
    scale: float = 1
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = "measurement"
    precision: int | None = None
    diagnostic: bool = False
    binary: bool = False
    default: bool = False  # also shown in Simple mode
    fallback: tuple[int, int, str, float] | None = None
    enum_map: dict[int, str] | None = None
    unsupported_models: frozenset[str] = frozenset()


_NO_EHC07 = frozenset({"EHC-07"})


def _t(key, name, nl, code, index, sub=0, scale=100, **kw) -> Extra:
    return Extra(key, name, nl, code, index, sub, "i16", scale, "°C", "temperature",
                 precision=1, **kw)


def _count(key, name, nl, code, index, sub=0, scale=1, unit=None, dc=None, **kw) -> Extra:
    return Extra(key, name, nl, code, index, sub, "u32", scale, unit, dc,
                 "total_increasing", precision=0 if scale == 1 else 1, **kw)


def _flag(key, name, nl, code, index, sub=0, dc=None, **kw) -> Extra:
    return Extra(key, name, nl, code, index, sub, "bool", device_class=dc,
                 state_class=None, binary=True, **kw)


def _enum(key, name, nl, code, index, sub, enum_map, **kw) -> Extra:
    return Extra(key, name, nl, code, index, sub, "enum", 1, None, "enum",
                 None, enum_map=enum_map, **kw)


EXTRAS: tuple[Extra, ...] = (
    # --- power ---
    Extra("electric_power", "Electrical power", "Elektrisch vermogen", "HM161",
          0x43B5, 0, "u16", 10, "kW", "power", precision=2, default=True),
    Extra("heat_output", "Heat output", "Warmte-afgifte", "AM047 / HM160",
          0x43B4, 0, "u16", 10, "kW", "power", precision=2, default=True,
          fallback=(0x505B, 0, "u32", 1000)),
    Extra("compressor_frequency", "Compressor frequency", "Compressorfrequentie", "",
          0x4353, 0, "u8", 1, "Hz", "frequency", precision=0),
    Extra("compressor_current", "Compressor current", "Stroom compressor", "HM062",
          0x4340, 0, "u16", 10, "A", "current", precision=1),
    Extra("odu_modulation", "Outdoor unit modulation", "Modulatie buitenunit", "",
          0x434B, 0, "u8", 1, None, None, precision=0),
    Extra("backup_power", "Backup boiler output power", "Vermogen bijverwarming", "HM040",
          0x4328, 0, "u8", 1, "%", None, precision=0),
    Extra("supply_voltage", "Outdoor unit supply voltage", "Voedingsspanning buitenunit",
          "HM096", 0x4379, 0, "u16", 1, "V", "voltage", precision=0, diagnostic=True,
          unsupported_models=_NO_EHC07),
    # --- water side ---
    Extra("water_flow", "Water flow", "Waterdebiet", "AM056",
          0x5083, 0, "u16", 100, "L/min", "volume_flow_rate", precision=1),
    Extra("odu_water_flow", "Outdoor unit water flow", "Waterdebiet buitenunit", "HM110",
          0x4385, 0, "u16", 100, "L/min", "volume_flow_rate", precision=1,
          unsupported_models=_NO_EHC07),
    Extra("pump_speed", "Pump speed", "Pomptoerental", "AM010",
          0x500C, 0, "u16", 10, "%", None, precision=0),
    Extra("odu_pump_modulation", "Outdoor unit pump modulation", "Modulatie pomp buitenunit",
          "HM123", 0x439B, 0, "u16", 10, "%", None, precision=0,
          unsupported_models=_NO_EHC07),
    # --- temperatures ---
    _t("hp_flow_setpoint", "Heat pump flow setpoint", "Setpunt aanvoer warmtepomp", "HM003",
       0x4303, 0),
    _t("hp_return_temperature", "Heat pump return temperature", "Retourtemperatuur warmtepomp",
       "HM002", 0x4302, 0),
    _t("average_flow_temperature", "Average flow temperature", "Gemiddelde aanvoertemperatuur",
       "HM020", 0x4314, 0),
    _t("control_temperature", "Control temperature", "Regeltemperatuur", "AM040",
       0x5031, 0),
    _t("odu_flow_temperature", "Outdoor unit flow temperature", "Aanvoertemperatuur buitenunit",
       "HM185", 0x435B, 0, unsupported_models=_NO_EHC07),
    _t("odu_air_temperature", "Outdoor unit air temperature", "Luchttemperatuur buitenunit",
       "HM098", 0x4377, 0, unsupported_models=_NO_EHC07),
    _t("condenser_temperature", "Condenser temperature", "Condensortemperatuur", "",
       0x434D, 0),
    _t("evaporator_temperature", "Evaporator temperature", "Verdampertemperatuur", "",
       0x434E, 0),
    _t("suction_temperature", "Compressor suction temperature", "Zuiggastemperatuur compressor",
       "", 0x434F, 0),
    _t("discharge_temperature", "Compressor discharge temperature", "Persgastemperatuur compressor",
       "", 0x4350, 0),
    _t("inverter_temperature", "Inverter temperature", "Invertertemperatuur", "HM094",
       0x4380, 0, diagnostic=True, unsupported_models=_NO_EHC07),
    Extra("zone_flow_setpoint", "Zone flow setpoint", "Setpunt aanvoer zone", "CM070",
          0x5408, 1, "u16", 100, "°C", "temperature", precision=1),
    _t("room_temperature", "Room temperature", "Kamertemperatuur", "CM030", 0x5404, 1, 10),
    _t("room_setpoint", "Room setpoint", "Gewenste kamertemperatuur", "CM190", 0x5419, 1, 10),
    _t("calculated_room_setpoint", "Calculated room setpoint", "Berekende kamertemperatuur",
       "CM280", 0x5436, 1),
    # --- other ---
    Extra("cop_threshold", "Hybrid COP threshold", "COP-drempel hybride", "HM032",
          0x4320, 0, "u16", 1000, None, None, precision=2),
    Extra("fan_speed", "Outdoor fan speed", "Ventilatortoerental buitenunit", "",
          0x4354, 0, "u16", 1, "rpm", None, precision=0),
    Extra("eev_opening", "Expansion valve opening", "Opening expansieventiel", "",
          0x4355, 0, "u16", 1, None, None, precision=0, diagnostic=True),
    Extra("seasonal_efficiency", "Seasonal efficiency", "Seizoensrendement", "AC013 / AC083",
          0x5147, 1, "u16", 100, None, None, precision=2,
          fallback=(0x508A, 0, "u8", 10)),
    # --- modes ---
    _enum("three_way_valve", "3-way valve", "Driewegklep", "AM037",
          0x5028, 0, THREE_WAY_VALVE),
    _enum("season_mode", "Season mode", "Seizoensmodus", "AM091",
          0x50A7, 0, SEASON_MODE),
    _enum("odu_operating_mode", "Outdoor unit operating mode", "Bedrijfsmodus buitenunit", "",
          0x434A, 0, HEATING_MODE),
    _enum("zone_mode", "Zone mode", "Zonemodus", "CM120",
          0x5410, 1, ZONE_MODE),
    _enum("zone_activity", "Zone activity", "Zone-activiteit", "CM130",
          0x5413, 1, ZONE_ACTIVITY),
    _enum("zone_heating_mode", "Zone heating mode", "Verwarmingsmodus zone", "CM200",
          0x541D, 1, HEATING_MODE),
    # --- energy ---
    _count("energy_consumed_cooling", "Electricity used cooling", "Stroomverbruik koelen",
           "AC007 / AC093", 0x512E, 1, 10, "kWh", "energy",
           fallback=(0x5046, 0, "u32", 1)),
    _count("energy_delivered_cooling", "Cooling delivered", "Koeling geleverd", "AC010",
           0x5087, 0, 1, "kWh", "energy"),
    _count("energy_consumed_backup", "Backup energy used", "Energieverbruik bijverwarming",
           "AC018", 0x5065, 0, 1, "kWh", "energy"),
    _count("energy_delivered_backup", "Backup heat delivered", "Warmte geleverd bijverwarming",
           "AC019", 0x507A, 0, 1, "kWh", "energy"),
    _count("energy_consumed_standby", "Standby electricity used", "Stand-by stroomverbruik",
           "AC032", 0x50DA, 0, 1, "kWh", "energy", diagnostic=True),
    # --- counters ---
    _count("compressor_hours", "Compressor hours", "Draaiuren compressor", "PC003",
           0x530C, unit="h", dc="duration"),
    _count("compressor_starts", "Compressor starts", "Starts compressor", "PC002", 0x530B),
    _count("heating_hours", "Heating hours", "Uren verwarmen", "PC000",
           0x5300, unit="h", dc="duration"),
    _count("cooling_hours", "Cooling hours", "Uren koelen", "PC005",
           0x530F, unit="h", dc="duration"),
    _count("power_on_hours", "Power-on hours", "Uren aan", "AC001", 0x5000, unit="h", dc="duration",
           diagnostic=True),
    _count("pump_hours", "Pump hours", "Draaiuren pomp", "AC026", 0x50AD, unit="h", dc="duration",
           diagnostic=True),
    _count("pump_starts", "Pump starts", "Starts pomp", "AC027", 0x50AE, diagnostic=True),
    _count("backup_heater_hours", "Backup hours", "Uren bijverwarming", "AC028",
           0x50AF, unit="h", dc="duration"),
    _count("backup_heater_starts", "Backup starts", "Starts bijverwarming", "AC030",
           0x50B1),
    _count("defrost_cycles", "Defrost cycles", "Aantal ontdooicycli", "HC011", 0x43C2,
           unsupported_models=_NO_EHC07),
    _count("defrost_duration", "Defrost duration", "Ontdooiduur", "HC010", 0x43C1,
           unit="min", dc="duration", diagnostic=True, unsupported_models=_NO_EHC07),
    # --- settings (read only) ---
    Extra("heating_curve_slope", "Heating curve slope", "Stooklijn helling", "CP230",
          0x3416, 1, "u8", 10, None, None, precision=1, diagnostic=True),
    Extra("heating_curve_base", "Heating curve base point", "Stooklijn voetpunt", "CP210",
          0x3414, 1, "u16", 10, "°C", "temperature", precision=1, diagnostic=True),
    Extra("max_flow_temperature", "Maximum flow temperature", "Maximale aanvoertemperatuur",
          "CP000", 0x3401, 1, "u16", 100, "°C", "temperature", precision=1, diagnostic=True),
    Extra("low_pressure_warning", "Low water pressure warning", "Waarschuwing lage waterdruk",
          "AP058", 0x302B, 0, "u8", 10, "bar", "pressure", precision=1, diagnostic=True),
    # --- on/off ---
    _flag("compressor_running", "Compressor running", "Compressor aan", "HM008", 0x4308,
          dc="running"),
    _flag("compressor_requested", "Compressor requested", "Compressor gevraagd", "HM030", 0x431E),
    _flag("pump_running", "Pump running", "Pomp aan", "AM015", 0x5012, dc="running"),
    _flag("defrosting", "Defrosting", "Ontdooien", "HM009", 0x4309, dc="running"),
    _flag("backup_1_active", "Backup stage 1 active", "Bijverwarming trap 1 aan", "HM012",
          0x430C, dc="running"),
    _flag("backup_2_active", "Backup stage 2 active", "Bijverwarming trap 2 aan", "HM013",
          0x430D, dc="running"),
    _flag("heat_pump_error", "Heat pump error", "Storing warmtepomp", "HM007", 0x4307,
          dc="problem"),
    _flag("frost_protection", "Frost protection", "Vorstbeveiliging", "", 0x502E, 1),
    _flag("heating_enabled", "Heating enabled", "Verwarmen ingeschakeld", "", 0x502E, 7),
)

BY_KEY = {e.key: e for e in EXTRAS}
DEFAULT_KEYS = [e.key for e in EXTRAS if e.default]


def extras_for_model(model: str | None) -> tuple[Extra, ...]:
    """Return optional datapoints supported by the given controller model."""
    if not model:
        return EXTRAS
    return tuple(e for e in EXTRAS if model not in e.unsupported_models)


_SIZE = {"i8": 1, "u8": 1, "bool": 1, "i16": 2, "u16": 2, "i32": 4, "u32": 4}
_NONE = {
    "i8": 0x80,
    "u8": 0xFF,
    "i16": 0x8000,
    "u16": 0xFFFF,
    "i32": 0x80000000,
    "u32": 0xFFFFFFFF,
}


def decode_raw(
    vtype: str,
    data: bytes | None,
    scale: float = 1,
    enum_map: dict[int, str] | None = None,
) -> float | int | bool | str | None:
    """Turn raw LE datapoint bytes into a value (None = not available)."""
    if not data:
        return None
    if vtype == "bool":
        return data[0] != 0 if len(data) == 1 else None
    if vtype == "enum":
        if len(data) not in (1, 2):
            return None
        raw = int.from_bytes(data, "little")
        sentinel = 0xFF if len(data) == 1 else 0xFFFF
        if raw == sentinel and (enum_map is None or raw not in enum_map):
            return None
        return enum_map.get(raw, "unknown") if enum_map is not None else raw
    if vtype == "u32":
        raw = uint32(data)
        if raw is None:
            return None
        return raw if scale == 1 else round(raw / scale, 3)

    size = _SIZE.get(vtype)
    if size is None or len(data) != size:
        return None
    raw = int.from_bytes(data, "little")
    if raw == _NONE[vtype]:
        return None
    if vtype == "i8" and raw >= 0x80:
        raw -= 0x100
    elif vtype == "i16" and raw >= 0x8000:
        raw -= 0x10000
    elif vtype == "i32" and raw >= 0x80000000:
        raw -= 0x100000000
    return raw if scale == 1 else round(raw / scale, 3)


def decode(extra: Extra, data: bytes | None) -> float | int | bool | str | None:
    return decode_raw(extra.vtype, data, extra.scale, extra.enum_map)


def block_bytes(extra: Extra, block: bytes) -> bytes | None:
    size = _SIZE.get(extra.vtype, 1)
    end = extra.sub + size
    return block[extra.sub:end] if len(block) >= end else None
