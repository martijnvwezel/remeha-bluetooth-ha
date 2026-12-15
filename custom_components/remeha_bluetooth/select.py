"""Writable choice settings (zone mode). Only with 'Allow writing' on."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RemehaConfigEntry
from .client import WriteError
from .controls import Control
from .entity import RemehaEntity, control_name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemehaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        RemehaSelect(coordinator, c) for c in coordinator.controls if c.platform == "select"
    )


class RemehaSelect(RemehaEntity, SelectEntity):
    def __init__(self, coordinator, control: Control) -> None:
        assert control.options is not None
        super().__init__(coordinator, SelectEntityDescription(
            key=control.key, translation_key=None if control.generated else control.key,
            options=list(control.options.values()),
            entity_category=EntityCategory.CONFIG if control.config else None,
        ))
        self._control = control
        control_name(self, control)

    @property
    def current_option(self) -> str | None:
        v = self._value
        return v if isinstance(v, str) and v in self.options else None

    async def async_select_option(self, option: str) -> None:
        try:
            await self.coordinator.async_write(self._control, option)
        except (WriteError, ValueError) as err:
            raise HomeAssistantError(str(err)) from err
