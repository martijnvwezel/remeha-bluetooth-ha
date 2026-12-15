"""Polls the heat pump over one long-lived BLE connection."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Mapping
from datetime import timedelta

from bleak import BleakClient
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import protocol as P
from .catalog import (
    BY_KEY,
    CLIMATE_KEYS,
    DEFAULT_KEYS,
    LEGIONELLA_OVERDUE_KEY,
    TIME_PROGRAMS,
    TUNER_KEYS,
    WEEKDAYS,
    Extra,
    decode_time_program_day,
    encode_time_program_day,
    time_program_object,
)
from .client import AuthError, RemehaData, RemehaSession, WriteError
from .controls import (
    CLIMATE_CONTROLS,
    CLIMATE_EXTRAS,
    CONTROLS_BY_KEY,
    SIMPLE_CONTROL_KEYS,
    TUNER_CONTROL_KEYS,
    Control,
)
from .discovery import build_discovered_menu
from .menu_controls import MENU_CONTROLS_BY_KEY, MENU_MODELS
from .const import (
    CONF_ALLOW_WRITE,
    CONF_CONTROLS,
    CONF_EXTRAS,
    CONF_MODE,
    CONF_MODEL,
    CONF_PIN,
    DOMAIN,
    MODE_ADVANCED,
    MODE_TUNER,
    TIME_PROGRAM_INTERVAL_S,
    UPDATE_INTERVAL_S,
)
from .pairing import InvalidPin, PairingError, async_ensure_paired

_LOGGER = logging.getLogger(__name__)
MENU_STORAGE_VERSION = 1
MENU_CACHE_FORMAT = 2


def menu_storage_key(entry_id: str) -> str:
    """Storage key for cached 0x502B menu descriptors of a config entry."""
    return f"{DOMAIN}.{entry_id}.menu"


def ha_language(hass: HomeAssistant | None) -> str:
    """Return 'nl' for Dutch Home Assistant UI, otherwise 'en'."""
    lang = (getattr(getattr(hass, "config", None), "language", None) or "").lower()
    return "nl" if lang.startswith("nl") else "en"


class CannotConnect(Exception):
    """Gateway not reachable."""


async def async_open_session(
    hass: HomeAssistant, address: str, pin: str
) -> tuple[BleakClient, RemehaSession]:
    """Bond (if needed), connect and authenticate. Used by flow and coordinator."""
    ble_device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if ble_device is None:
        raise CannotConnect("Gateway not in range")

    details = ble_device.details if isinstance(ble_device.details, dict) else {}
    await async_ensure_paired(address, pin, details.get("path"))

    client = await establish_connection(
        BleakClientWithServiceCache, ble_device, ble_device.name or address,
        max_attempts=4,
    )
    try:
        session = RemehaSession(client)
        await session.authenticate()
    except BaseException:
        await client.disconnect()
        raise
    return client, session


def default_keys(mode: str | None) -> list[str]:
    """Default datapoint selection for a level (Advanced starts from Tuner)."""
    return list(TUNER_KEYS) if mode in (MODE_TUNER, MODE_ADVANCED) else list(DEFAULT_KEYS)


def default_control_keys(mode: str | None) -> list[str]:
    """Default control selection for a level (Advanced starts from Tuner)."""
    return list(TUNER_CONTROL_KEYS if mode in (MODE_TUNER, MODE_ADVANCED) else SIMPLE_CONTROL_KEYS)


def selected_keys(entry: ConfigEntry) -> list[str]:
    mode = entry.options.get(CONF_MODE)
    if mode == MODE_ADVANCED:
        return list(entry.options.get(CONF_EXTRAS, default_keys(mode)))
    return default_keys(mode)


def active_extras(
    entry: ConfigEntry,
    model_code: str | None = None,
    discovered: Mapping[str, Extra] | None = None,
) -> list[Extra]:
    """Optional datapoints to read for the chosen level, supported by this model."""
    model = model_code or entry.data.get(CONF_MODEL)
    is_adv = entry.options.get(CONF_MODE) == MODE_ADVANCED
    out: list[Extra] = []
    for k in selected_keys(entry):
        if k in BY_KEY:
            extra = BY_KEY[k]
            if not model or model not in extra.unsupported_models:
                out.append(extra)
        elif is_adv and discovered is not None and k in discovered:
            out.append(discovered[k])
    return out


def legionella_overdue_enabled(extras: list[Extra]) -> bool:
    """The computed 'overdue' check needs both the schedule and the last run."""
    keys = {e.key for e in extras}
    return {"legionella_frequency", "legionella_last_run"} <= keys


def active_time_programs(entry: ConfigEntry) -> list[str]:
    return [k for k in selected_keys(entry) if k in TIME_PROGRAMS]


def control_by_key(key: str) -> Control | None:
    return CONTROLS_BY_KEY.get(key) or MENU_CONTROLS_BY_KEY.get(key)


def active_controls(
    entry: ConfigEntry,
    model_code: str | None = None,
    discovered: Mapping[str, Control] | None = None,
) -> list[Control]:
    """Writable settings: only when the user switched on 'Allow writing'."""
    if not entry.options.get(CONF_ALLOW_WRITE, False):
        return []
    mode = entry.options.get(CONF_MODE)
    keys = default_control_keys(mode)
    if mode == MODE_ADVANCED:
        keys = entry.options.get(CONF_CONTROLS, keys)
    model = model_code or entry.data.get(CONF_MODEL)
    out: list[Control] = []
    for k in keys:
        c = CONTROLS_BY_KEY.get(k)
        if c is not None:
            out.append(c)
            continue
        if mode != MODE_ADVANCED:
            continue
        if discovered is not None:
            if k in discovered:
                out.append(discovered[k])
        elif model in MENU_MODELS and k in MENU_CONTROLS_BY_KEY:
            out.append(MENU_CONTROLS_BY_KEY[k])
    return out


def climate_enabled(entry: ConfigEntry) -> bool:
    """The thermostat (zone CIRCA) is there on every level once writing is allowed."""
    return bool(entry.options.get(CONF_ALLOW_WRITE, False))


class RemehaCoordinator(DataUpdateCoordinator[RemehaData]):
    """Keeps the BLE session open and reads all values every interval."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_S),
        )
        self.address: str = entry.data[CONF_ADDRESS]
        self._pin: str = entry.data[CONF_PIN]
        self.model_code: str | None = entry.data.get(CONF_MODEL)
        self._client: BleakClient | None = None
        self._session: RemehaSession | None = None
        self._lock = asyncio.Lock()
        self._menu_store: Store[dict] = Store(hass, MENU_STORAGE_VERSION, menu_storage_key(entry.entry_id))
        self.discovered_descriptors: list[P.MenuDescriptor] | None = None
        self._menu_model: str | None = None
        self.discovered_extras: tuple[Extra, ...] = ()
        self.discovered_controls: tuple[Control, ...] = ()
        self.discovered_extras_by_key: dict[str, Extra] = {}
        self.discovered_controls_by_key: dict[str, Control] = {}
        self.granted_level: int = P.AUTH_LEVEL
        self.extras: list[Extra] = active_extras(entry, self.model_code)
        self.controls: list[Control] = active_controls(entry, self.model_code)
        self.climate: bool = climate_enabled(entry)
        self.time_programs: list[str] = active_time_programs(entry)
        self.legionella_overdue: bool = legionella_overdue_enabled(self.extras)
        self._tp_values: dict[str, dict] = {}
        self._tp_read_at = 0.0

    @property
    def _reads(self) -> list[Extra]:
        reads = self.extras + [c.as_extra() for c in self.controls]
        if self.climate:
            reads += [BY_KEY[k] for k in CLIMATE_KEYS] + list(CLIMATE_EXTRAS)
        out, seen = [], set()
        for e in reads:  # the thermostat reuses keys that may also be picked as entities
            if e.key not in seen:
                seen.add(e.key)
                out.append(e)
        return out

    async def _ensure_connected(self) -> RemehaSession:
        if self._client is None or not self._client.is_connected or self._session is None:
            await self._close()
            self._client, self._session = await async_open_session(
                self.hass, self.address, self._pin
            )
            if self._session.device_model and self._session.device_model != self.model_code:
                self.model_code = self._session.device_model
                if self._menu_model and self._menu_model != self.model_code:
                    self.discovered_descriptors = None
                    self._menu_model = None
                self._rebuild_discovered()
        return self._session

    @property
    def has_discovered_menu(self) -> bool:
        """True once live 0x502B discovery has completed or loaded from cache."""
        return self.discovered_descriptors is not None

    def _refresh_selection(self) -> None:
        disc_e = self.discovered_extras_by_key if self.has_discovered_menu else None
        disc_c = self.discovered_controls_by_key if self.has_discovered_menu else None
        self.extras = active_extras(self.config_entry, self.model_code, disc_e)
        self.controls = active_controls(self.config_entry, self.model_code, disc_c)
        self.legionella_overdue = legionella_overdue_enabled(self.extras)

    def _rebuild_discovered(self) -> None:
        if self.discovered_descriptors is None:
            self.discovered_extras = ()
            self.discovered_controls = ()
            self.discovered_extras_by_key = {}
            self.discovered_controls_by_key = {}
        else:
            extras, controls = build_discovered_menu(
                self.discovered_descriptors,
                model=self.model_code,
                lang=ha_language(self.hass),
            )
            self.discovered_extras = extras
            self.discovered_controls = controls
            self.discovered_extras_by_key = {e.key: e for e in extras}
            self.discovered_controls_by_key = {c.key: c for c in controls}
        self._refresh_selection()

    async def async_load_menu(self) -> None:
        """Load cached 0x502B descriptors from Home Assistant storage."""
        try:
            raw = await self._menu_store.async_load()
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not load cached device menu: %s", err)
            return
        if (
            not isinstance(raw, dict)
            or raw.get("format") != MENU_CACHE_FORMAT
            or not isinstance(raw.get("descriptors"), list)
        ):
            return
        saved_model = raw.get("model")
        if saved_model and self.model_code and saved_model != self.model_code:
            return
        try:
            descs = [P.MenuDescriptor.from_list(row) for row in raw["descriptors"]]
        except (TypeError, ValueError, IndexError) as err:
            _LOGGER.warning("Ignoring corrupt cached device menu: %s", err)
            return
        granted = raw.get("granted_level")
        if isinstance(granted, int) and not isinstance(granted, bool):
            self.granted_level = granted
        self.discovered_descriptors = descs
        self._menu_model = saved_model if isinstance(saved_model, str) else None
        self._rebuild_discovered()

    async def async_discover_menu(self, *, force: bool = False) -> bool:
        """Read 0x502B descriptors from the heat pump and persist them in storage."""
        if not force and self.has_discovered_menu:
            return True
        async with self._lock:
            session = await self._ensure_connected()
            read_menu = getattr(session, "read_menu", None)
            if not (isinstance(session, RemehaSession) or inspect.iscoroutinefunction(read_menu)):
                return False
            descs = await read_menu()
            granted = getattr(session, "granted_level", None)
        if descs is None or not isinstance(descs, (list, tuple)):
            return False
        self.discovered_descriptors = list(descs)
        self._menu_model = self.model_code
        if isinstance(granted, int) and not isinstance(granted, bool):
            self.granted_level = granted
        self._rebuild_discovered()
        try:
            await self._menu_store.async_save({
                "format": MENU_CACHE_FORMAT,
                "model": self.model_code,
                "granted_level": self.granted_level,
                "descriptors": [d.to_list() for d in self.discovered_descriptors],
            })
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Could not save cached device menu: %s", err)
        return True

    async def _async_update_data(self) -> RemehaData:
        async with self._lock:
            was_connected = self._client is not None and self._client.is_connected
            for attempt in range(2 if was_connected else 1):
                try:
                    session = await self._ensure_connected()
                    data = await session.read_all(self._reads)
                    await self._read_time_programs(session, data)
                    return data
                except InvalidPin as err:
                    await self._close()
                    raise UpdateFailed("The gateway refused the PIN") from err
                except (CannotConnect, AuthError, PairingError, Exception) as err:  # noqa: BLE001
                    await self._close()
                    if attempt == 0 and was_connected:
                        _LOGGER.debug("BLE read failed on existing link (%s); reconnecting once", err)
                        continue
                    raise UpdateFailed(f"No connection with the heat pump: {err}") from err
            raise UpdateFailed("No connection with the heat pump")

    async def _read_time_programs(self, session: RemehaSession, data: RemehaData) -> None:
        """Read the selected weekly program(s), at most every 10 minutes (14 single reads)."""
        if not self.time_programs:
            return
        if time.monotonic() - self._tp_read_at >= TIME_PROGRAM_INTERVAL_S or not self._tp_values:
            for key in self.time_programs:
                _l, _n, (sel_idx, sel_sub), bases = TIME_PROGRAMS[key]
                sel = await session.read(sel_idx, sel_sub)
                prog = sel[0] if sel and sel[0] < len(bases) else None
                if prog is None:
                    continue
                days = {}
                for i, day in enumerate(WEEKDAYS):
                    days[day] = decode_time_program_day(await session.read(bases[prog] + i, 1))
                self._tp_values[key] = {"program": prog + 1, "days": days}
            self._tp_read_at = time.monotonic()
        for key in self.time_programs:
            data.values[key] = self._tp_values.get(key)

    async def async_read_detail(
        self, index: int, sub: int, element: int
    ) -> P.SingleResponse | None:
        """Read one object on the open session with SDO abort details (diagnostics)."""
        async with self._lock:
            session = await self._ensure_connected()
            return await session.read_detail(index, sub, element)

    async def async_write(self, control: Control, value: float | str) -> None:
        """Write one setting (read -> write -> read back), then refresh all values."""
        if control not in self.controls and not (self.climate and control in CLIMATE_CONTROLS):
            raise WriteError("Writing is not enabled for this setting")
        raw = control.encode(value)
        async with self._lock:
            session = await self._ensure_connected()
            back = await session.write(control.index, control.sub, raw)
        if back is not None and back[: len(raw)] != raw:
            raise WriteError(
                f"{control.code}: wrote {raw.hex()} but read back {back.hex()}"
            )
        await self.async_request_refresh()

    async def async_write_time_program(self, key: str, program: int, day: str,
                                       slots: list[tuple[str, str]]) -> bytes:
        """Write one day of a weekly program (19-byte Struct, segmented write)."""
        if not self.config_entry.options.get(CONF_ALLOW_WRITE, False):
            raise WriteError("Writing is not enabled (options: Allow writing settings)")
        index, sub = time_program_object(key, program, day)
        raw = encode_time_program_day(slots)
        async with self._lock:
            session = await self._ensure_connected()
            back = await session.write(index, sub, raw)
        if back != raw:
            raise WriteError(
                f"Time program 0x{index:04X}:{sub}: wrote {raw.hex()} but read back "
                f"{back.hex() if back else None}"
            )
        self._tp_read_at = 0.0  # re-read the programs on the next refresh
        await self.async_request_refresh()
        return raw

    async def async_read_raw(self, index: int, sub: int, element: int) -> bytes | None:
        """Read one object on the open session (diagnostics)."""
        resp = await self.async_read_detail(index, sub, element)
        if resp is None:
            return None
        return resp.data

    async def _close(self) -> None:
        client, self._client, self._session = self._client, None, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass

    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        async with self._lock:
            await self._close()
