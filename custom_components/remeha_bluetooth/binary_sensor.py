"""On/off datapoints (compressor, pump, defrost, ...), chosen in Advanced mode,
plus the computed 'Anti-legionella overdue' check."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import RemehaConfigEntry
from .catalog import LEGIONELLA_OVERDUE_DAYS, LEGIONELLA_OVERDUE_KEY, legionella_overdue
from .entity import RemehaEntity, control_name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RemehaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    for e in coordinator.extras:
        if e.binary:
            ent = RemehaBinarySensor(
                coordinator,
                BinarySensorEntityDescription(
                    key=e.key, translation_key=None if e.generated else e.key,
                    device_class=BinarySensorDeviceClass(e.device_class) if e.device_class else None,
                    entity_category=EntityCategory.DIAGNOSTIC if e.diagnostic else None,
                ),
            )
            control_name(ent, e)
            entities.append(ent)
    if coordinator.legionella_overdue:
        entities.append(RemehaLegionellaOverdue(coordinator, BinarySensorEntityDescription(
            key=LEGIONELLA_OVERDUE_KEY, translation_key=LEGIONELLA_OVERDUE_KEY,
            device_class=BinarySensorDeviceClass.PROBLEM,
        )))
    async_add_entities(entities)


class RemehaBinarySensor(RemehaEntity, BinarySensorEntity):
    @property
    def is_on(self) -> bool | None:
        return self._value


class RemehaLegionellaOverdue(RemehaEntity, BinarySensorEntity):
    """On when the last successful anti-legionella run is older than the schedule allows
    (weekly: > 8 days, daily: > 2 days). Unknown when the schedule is off or external."""

    @property
    def is_on(self) -> bool | None:
        values = self.coordinator.data.values
        now = dt_util.now().replace(tzinfo=None)  # the controller keeps local time
        return legionella_overdue(values.get("legionella_frequency"),
                                  values.get("legionella_last_run"), now)

    @property
    def extra_state_attributes(self) -> dict:
        return {"max_days": LEGIONELLA_OVERDUE_DAYS.get(
            self.coordinator.data.values.get("legionella_frequency") or "")}
