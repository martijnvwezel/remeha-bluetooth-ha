"""Writable times of day (silent mode start/end, 10-minute steps). Only with 'Allow writing' on."""

from __future__ import annotations

import datetime as dt

from homeassistant.components.time import TimeEntity, TimeEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RemehaConfigEntry
from .client import WriteError
from .controls import Control, time10_to_time
from .entity import RemehaEntity, control_name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemehaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        RemehaTime(coordinator, c) for c in coordinator.controls if c.platform == "time"
    )


class RemehaTime(RemehaEntity, TimeEntity):
    def __init__(self, coordinator, control: Control) -> None:
        super().__init__(coordinator, TimeEntityDescription(
            key=control.key, translation_key=None if control.generated else control.key,
            entity_category=EntityCategory.CONFIG if control.config else None,
        ))
        self._control = control
        control_name(self, control)

    @property
    def native_value(self) -> dt.time | None:
        return time10_to_time(self._value)

    async def async_set_value(self, value: dt.time) -> None:
        # the heat pump stores 10-minute steps: round down
        value = value.replace(minute=value.minute - value.minute % 10, second=0, microsecond=0)
        try:
            await self.coordinator.async_write(self._control, value)
        except (WriteError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err
