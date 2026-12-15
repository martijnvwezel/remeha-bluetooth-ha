"""Remeha heat pump via the built-in Bluetooth module (EHC-07/12/15/16, CU-*)."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .catalog import (
    BY_KEY,
    LEGIONELLA_OVERDUE_KEY,
    SETPOINT_CODES,
    TIME_PROGRAMS,
    WEEKDAYS,
    encode_time_program_day,
)
from .client import WriteError
from .controls import CONTROLS_BY_KEY
from .menu_controls import MENU_CONTROLS_BY_KEY
from .const import CONF_CONTROLS, CONF_EXTRAS, CONF_MODE, CONF_MODEL, DOMAIN, MODE_ADVANCED, THERMOSTAT_KEY
from .coordinator import MENU_STORAGE_VERSION, RemehaCoordinator, menu_storage_key
from .pairing import async_remove_bond

PLATFORMS = [
    Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.NUMBER, Platform.SELECT, Platform.SENSOR,
    Platform.SWITCH, Platform.TIME,
]

type RemehaConfigEntry = ConfigEntry[RemehaCoordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

READ_SCHEMA = vol.Schema(
    {
        vol.Required("index"): vol.Any(cv.positive_int, cv.string),
        vol.Optional("sub", default=0): cv.positive_int,
        vol.Optional("element", default=1): cv.positive_int,
    }
)


SLOT_SCHEMA = vol.Schema({
    vol.Required("time"): cv.string,
    vol.Required("type"): vol.In(list(SETPOINT_CODES)),
})
TIME_PROGRAM_SCHEMA = vol.Schema({
    vol.Required("kind"): vol.In(["heating", "hot_water"]),
    vol.Required("program"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3)),
    vol.Required("days"): vol.All(cv.ensure_list, [vol.In(list(WEEKDAYS))]),
    vol.Required("switch_points"): vol.All(cv.ensure_list, [SLOT_SCHEMA], vol.Length(max=6)),
})
_KIND = {"heating": "ch_time_program", "hot_water": "dhw_time_program"}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the read_object (diagnostics) and set_time_program services."""

    async def set_time_program(call: ServiceCall) -> None:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("No Remeha Bluetooth device set up")
        coordinator = entries[0].runtime_data
        slots = [(p["time"], p["type"]) for p in call.data["switch_points"]]
        try:
            encode_time_program_day(slots)  # validate before touching the heat pump
            for day in call.data["days"]:
                await coordinator.async_write_time_program(
                    _KIND[call.data["kind"]], call.data["program"], day, slots)
        except (ValueError, WriteError) as err:
            raise HomeAssistantError(str(err)) from err

    hass.services.async_register(
        DOMAIN, "set_time_program", set_time_program, schema=TIME_PROGRAM_SCHEMA,
    )

    async def read_object(call: ServiceCall) -> ServiceResponse:
        index = call.data["index"]
        index = int(index, 0) if isinstance(index, str) else index
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("No Remeha Bluetooth device set up")
        resp = await entries[0].runtime_data.async_read_detail(
            index, call.data["sub"], call.data["element"]
        )
        if resp is None:
            raise HomeAssistantError("No answer from the gateway")
        data = resp.data
        out: ServiceResponse = {
            "hex": data.hex(),
            "sdo_abort": f"0x{resp.abort_code:08X}" if resp.is_abort and resp.abort_code is not None else None,
            "int16": [
                int.from_bytes(data[i:i + 2], "little", signed=True)
                for i in range(0, len(data) - 1, 2)
            ],
        }
        if not resp.is_abort and len(data) == 4:
            out["uint32"] = int.from_bytes(data, "little")
        return out

    hass.services.async_register(
        DOMAIN, "read_object", read_object, schema=READ_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    async def refresh_menu(call: ServiceCall) -> ServiceResponse:
        entries = hass.config_entries.async_loaded_entries(DOMAIN)
        if not entries:
            raise HomeAssistantError("No Remeha Bluetooth device set up")
        entry = entries[0]
        coordinator = entry.runtime_data
        try:
            ok = await coordinator.async_discover_menu(force=True)
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(f"Could not read 0x502B menu: {err}") from err
        if not ok:
            raise HomeAssistantError("Timed out reading 0x502B menu from the heat pump")
        result: ServiceResponse = {
            "descriptors": len(coordinator.discovered_descriptors or ()),
            "read_options": len(coordinator.discovered_extras),
            "write_options": len(coordinator.discovered_controls),
            "granted_level": coordinator.granted_level,
        }
        hass.async_create_task(hass.config_entries.async_reload(entry.entry_id))
        return result

    hass.services.async_register(
        DOMAIN, "refresh_menu", refresh_menu, schema=vol.Schema({}),
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: RemehaConfigEntry) -> bool:
    coordinator = RemehaCoordinator(hass, entry)
    await coordinator.async_load_menu()
    await coordinator.async_config_entry_first_refresh()
    if coordinator.model_code and entry.data.get(CONF_MODEL) != coordinator.model_code:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_MODEL: coordinator.model_code}
        )
    if entry.options.get(CONF_MODE) == MODE_ADVANCED and not coordinator.has_discovered_menu:
        before = {e.key for e in coordinator.extras} | {c.key for c in coordinator.controls}
        try:
            discovered = await coordinator.async_discover_menu()
        except Exception:  # noqa: BLE001
            discovered = False
        if discovered:
            after = {e.key for e in coordinator.extras} | {c.key for c in coordinator.controls}
            if after != before:
                await coordinator.async_refresh()
    preserve_unloaded = (
        set()
        if coordinator.has_discovered_menu
        else {
            k for k in (*entry.options.get(CONF_EXTRAS, ()), *entry.options.get(CONF_CONTROLS, ()))
            if isinstance(k, str) and k.startswith(("m_", "r_"))
        }
    )
    active_domains: dict[str, set[str]] = {}
    for e in coordinator.extras:
        active_domains.setdefault(e.key, set()).add("binary_sensor" if e.binary else "sensor")
    for c in coordinator.controls:
        active_domains.setdefault(c.key, set()).add(c.platform)
    for k in coordinator.time_programs:
        active_domains.setdefault(k, set()).add("sensor")
    if coordinator.climate:
        active_domains.setdefault(THERMOSTAT_KEY, set()).add("climate")
    if coordinator.legionella_overdue:
        active_domains.setdefault(LEGIONELLA_OVERDUE_KEY, set()).add("binary_sensor")
    _remove_unused_entities(hass, entry, active_domains, preserve_unloaded)
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


def _remove_unused_entities(
    hass: HomeAssistant,
    entry: ConfigEntry,
    active_domains: dict[str, set[str]],
    preserve_any_domain: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Drop optional or migrated entities no longer active in their domain."""
    registry = er.async_get(hass)
    prefix = f"{entry.data[CONF_ADDRESS]}_"
    for ent in er.async_entries_for_config_entry(registry, entry.entry_id):
        key = ent.unique_id.removeprefix(prefix)
        known = (key in BY_KEY or key in CONTROLS_BY_KEY or key in MENU_CONTROLS_BY_KEY
                 or key in TIME_PROGRAMS or key in (THERMOSTAT_KEY, LEGIONELLA_OVERDUE_KEY)
                 or key.startswith(("m_", "r_")))
        if known and key not in preserve_any_domain:
            ent_domain = ent.entity_id.partition(".")[0]
            if ent_domain not in active_domains.get(key, ()):
                registry.async_remove(ent.entity_id)


async def async_unload_entry(hass: HomeAssistant, entry: RemehaConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if ok:
        await entry.runtime_data.async_shutdown()
    return ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget the Bluetooth bond and cached device menu so a new setup starts clean."""
    try:
        await Store(hass, MENU_STORAGE_VERSION, menu_storage_key(entry.entry_id)).async_remove()
    except Exception:  # noqa: BLE001
        pass
    try:
        await async_remove_bond(entry.data[CONF_ADDRESS])
    except Exception:  # noqa: BLE001
        pass
