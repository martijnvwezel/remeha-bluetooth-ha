"""Thermostat for zone CIRCA. Only with 'Allow writing settings' on (every level).

Reads: CM030 room temperature, CM190 current room setpoint, CM120 current zone mode,
AM012 status (for what it is doing) and AP028 cooling configuration.
Target temperature, written to the setpoint the heat pump uses in its current mode:
  manual            -> CP200 (manual room setpoint)
  schedule/temporary -> CP510 (temporary room setpoint, the "override until the next
                       switch point" of the Remeha app; the zone mode itself is not
                       written: the device menu only allows 0..2 for CP320)
  frost protection  -> refused (pick another preset first)
  cooling (forced)  -> CP140 (cooling room setpoint)
Cooling is only offered when AP028 says cooling is installed (active or free cooling):
then the modes are heat_cool (automatic by season) and cool (AP015 forced cooling).
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RemehaConfigEntry
from .client import WriteError
from .const import THERMOSTAT_KEY
from .controls import CLIMATE_CONTROLS_BY_KEY, Control
from .entity import RemehaEntity

PRESETS = ["scheduling", "manual", "antifrost", "temporary"]
SETTABLE_PRESETS = ("scheduling", "manual", "antifrost")

# AM012 status -> what the heat pump is doing for the zone
_ACTION = {3: HVACAction.HEATING, 15: HVACAction.HEATING, 16: HVACAction.HEATING,
           7: HVACAction.COOLING, 18: HVACAction.COOLING}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemehaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    if coordinator.climate:
        async_add_entities([RemehaThermostat(coordinator)])


def _num(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class RemehaThermostat(RemehaEntity, ClimateEntity):
    _attr_min_temp = 5.0    # CP200 / CP510 limits from the device menu
    _attr_max_temp = 30.0
    _attr_target_temperature_step = 0.5
    _attr_preset_modes = PRESETS
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE
    )

    if hasattr(ClimateEntity, "native_temperature_unit"):
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS

        @property
        def native_current_temperature(self) -> float | None:
            return _num(self._values.get("room_temperature"))

        @property
        def native_target_temperature(self) -> float | None:
            return _num(self._values.get("room_setpoint"))
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS

        @property
        def current_temperature(self) -> float | None:
            return _num(self._values.get("room_temperature"))

        @property
        def target_temperature(self) -> float | None:
            return _num(self._values.get("room_setpoint"))

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, ClimateEntityDescription(
            key=THERMOSTAT_KEY, translation_key=THERMOSTAT_KEY,
        ))

    @property
    def _values(self) -> dict:
        return self.coordinator.data.values

    @property
    def _cooling(self) -> bool:
        return self._values.get("cooling_config") in ("active", "free")

    @property
    def preset_mode(self) -> str | None:
        mode = self._values.get("zone_mode")
        return mode if mode in PRESETS else None

    @property
    def hvac_modes(self) -> list[HVACMode]:
        return [HVACMode.HEAT_COOL, HVACMode.COOL] if self._cooling else [HVACMode.HEAT]

    @property
    def hvac_mode(self) -> HVACMode:
        if not self._cooling:
            return HVACMode.HEAT
        forced = self._values.get("set_forced_cooling")
        return HVACMode.COOL if forced == 1 else HVACMode.HEAT_COOL

    @property
    def hvac_action(self) -> HVACAction | None:
        code = self._values.get("status_code")
        if not isinstance(code, int):
            return None
        action = _ACTION.get(code, HVACAction.IDLE)
        if action == HVACAction.COOLING and not self._cooling:
            return HVACAction.IDLE
        return action

    async def _write(self, key: str, value) -> None:
        control: Control = CLIMATE_CONTROLS_BY_KEY[key]
        try:
            await self.coordinator.async_write(control, value)
        except (WriteError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        if self.hvac_mode == HVACMode.COOL:
            key = "set_cooling_room_setpoint"
        else:
            mode = self._values.get("zone_mode")
            if mode == "manual":
                key = "set_manual_room_setpoint"
            elif mode in ("scheduling", "temporary"):
                key = "set_temporary_room_setpoint"
            else:
                raise ServiceValidationError(
                    "The zone is in frost protection (or its mode is unknown): "
                    "choose the schedule or manual preset first"
                )
        await self._write(key, float(temp))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode not in SETTABLE_PRESETS:
            raise ServiceValidationError(
                "Temporary starts by itself when you change the temperature in schedule mode"
            )
        await self._write("set_zone_mode", preset_mode)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(f"Mode {hvac_mode} is not available on this heat pump")
        if hvac_mode == self.hvac_mode:
            return
        await self._write("set_forced_cooling", hvac_mode == HVACMode.COOL)
