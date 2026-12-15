"""Shared base: every entity belongs to the one "Heat pump" device."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_MODEL, CONF_SERIAL, DOMAIN, MODEL_NAMES
from .coordinator import RemehaCoordinator
from .discovery import format_generated_label


def _device_model(coordinator: RemehaCoordinator) -> str:
    code = coordinator.model_code or coordinator.config_entry.data.get(CONF_MODEL)
    if not code:
        return "Remeha Bluetooth module"
    return MODEL_NAMES.get(code, f"{code} Bluetooth module")


class RemehaEntity(CoordinatorEntity[RemehaCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: RemehaCoordinator, desc: EntityDescription) -> None:
        super().__init__(coordinator)
        self.entity_description = desc
        address = coordinator.address
        self._attr_unique_id = f"{address}_{desc.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, address)},
            connections={(CONNECTION_BLUETOOTH, address)},
            manufacturer="Remeha",
            model=_device_model(coordinator),
            serial_number=coordinator.config_entry.data.get(CONF_SERIAL),
            translation_key="heat_pump",
        )

    @property
    def _value(self):
        return self.coordinator.data.values.get(self.entity_description.key)


def control_name(entity: RemehaEntity, control) -> None:
    """Generated (Advanced menu) items have no translation: name them 'CODE name'."""
    if control.generated:
        hass = getattr(entity.coordinator, "hass", None)
        lang = (getattr(getattr(hass, "config", None), "language", None) or "").lower()
        name = control.name_nl if lang.startswith("nl") else control.name
        entity._attr_name = format_generated_label(control.code, name, control.index)
