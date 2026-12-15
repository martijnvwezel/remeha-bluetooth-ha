"""Setup: pick the Remeha Bluetooth module (EHC-*/CU-*), type the PIN, done."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .catalog import TIME_PROGRAMS, extras_for_model
from .client import AuthError
from .const import (
    BDR_MANUFACTURER_ID,
    CONF_ALLOW_WRITE,
    CONF_CONTROLS,
    CONF_RESET_SELECTION,
    MODES,
    CONF_EXTRAS,
    CONF_MODE,
    CONF_MODEL,
    CONF_PIN,
    CONF_SERIAL,
    DOMAIN,
    MODE_ADVANCED,
    MODE_SIMPLE,
    NAME_PREFIXES,
)
from .controls import CONTROLS
from .coordinator import (
    CannotConnect,
    async_open_session,
    default_control_keys,
    default_keys,
    ha_language,
)
from .discovery import format_generated_label
from .menu_controls import MENU_CONTROLS, MENU_MODELS
from .pairing import InvalidPin, PairingError

_LOGGER = logging.getLogger(__name__)

PIN_SCHEMA = vol.Schema({vol.Required(CONF_PIN): str})


def _clean_pin(pin: str) -> str:
    return "".join(c for c in pin if c.isdigit())


def _is_remeha_device(info: BluetoothServiceInfoBleak) -> bool:
    name = info.name or ""
    if name.startswith(NAME_PREFIXES):
        return True
    mfr = info.manufacturer_data or {}
    return BDR_MANUFACTURER_ID in mfr and mfr[BDR_MANUFACTURER_ID].startswith(b"R")


class RemehaConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> RemehaOptionsFlow:
        return RemehaOptionsFlow()

    def __init__(self) -> None:
        self._address: str | None = None
        self._name: str | None = None
        self._model: str | None = None
        self._found: dict[str, str] = {}

    async def _try_pin(self, pin: str) -> str | None:
        """Connect, bond and read once. Returns an error key or None."""
        assert self._address
        if len(pin) != 6:
            return "pin_format"
        try:
            client, session = await async_open_session(self.hass, self._address, pin)
            try:
                await session.read_all()
                if session.device_model:
                    self._model = session.device_model
            finally:
                await client.disconnect()
        except InvalidPin:
            return "invalid_pin"
        except (CannotConnect, PairingError):
            _LOGGER.exception("Could not connect/bond")
            return "cannot_connect"
        except AuthError:
            _LOGGER.exception("Handshake failed")
            return "auth_failed"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error")
            return "cannot_connect"
        return None

    # -- discovered automatically -------------------------------------------
    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address
        self._name = discovery_info.name
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_pin()

    # -- added by hand ------------------------------------------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            self._name = self._found.get(self._address, self._address)
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return await self.async_step_pin()

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if _is_remeha_device(info) and info.address not in configured:
                self._found[info.address] = f"{info.name} ({info.address})"
        if not self._found:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._found)}),
        )

    async def async_step_pin(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            pin = _clean_pin(user_input[CONF_PIN])
            if (err := await self._try_pin(pin)) is None:
                name = (self._name or "").split(" (", 1)[0]
                parts = name.split("_", 1)
                model = self._model or (parts[0] if len(parts) == 2 else None)
                serial = parts[1] if len(parts) == 2 else None
                data: dict[str, Any] = {
                    CONF_ADDRESS: self._address,
                    CONF_PIN: pin,
                    CONF_SERIAL: serial,
                }
                if model:
                    data[CONF_MODEL] = model
                return self.async_create_entry(title="Heat pump", data=data)
            errors["base"] = err
        return self.async_show_form(
            step_id="pin",
            data_schema=PIN_SCHEMA,
            errors=errors,
            description_placeholders={"name": self._name or ""},
        )


class RemehaOptionsFlow(OptionsFlowWithReload):
    """Simple / Tuner = a fixed set. Advanced = tick datapoints and settings yourself.

    'Reset to default selection' puts the ticked lists back to the level's defaults.
    It only changes which entities Home Assistant shows; nothing is written to the
    heat pump.
    """

    def _model(self) -> str | None:
        runtime = getattr(self.config_entry, "runtime_data", None)
        return (getattr(runtime, "model_code", None) if runtime else None) or \
            self.config_entry.data.get(CONF_MODEL)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            self._allow_write = bool(user_input.get(CONF_ALLOW_WRITE, False))
            self._reset = bool(user_input.get(CONF_RESET_SELECTION, False))
            mode = user_input[CONF_MODE]
            if mode == MODE_ADVANCED:
                return await self.async_step_advanced()
            data: dict[str, Any] = {CONF_MODE: mode, CONF_ALLOW_WRITE: self._allow_write}
            if not self._reset:  # keep an earlier Advanced pick for when they switch back
                for k in (CONF_EXTRAS, CONF_CONTROLS):
                    if k in self.config_entry.options:
                        data[k] = self.config_entry.options[k]
            return self.async_create_entry(data=data)
        mode = self.config_entry.options.get(CONF_MODE, MODE_SIMPLE)
        allow = self.config_entry.options.get(CONF_ALLOW_WRITE, False)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Required(CONF_MODE, default=mode): SelectSelector(SelectSelectorConfig(
                    options=MODES,
                    translation_key=CONF_MODE,
                    mode=SelectSelectorMode.LIST,
                )),
                vol.Required(CONF_ALLOW_WRITE, default=allow): bool,
                vol.Required(CONF_RESET_SELECTION, default=False): bool,
            }),
        )

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        allow = getattr(self, "_allow_write",
                        self.config_entry.options.get(CONF_ALLOW_WRITE, False))
        if user_input is not None and CONF_EXTRAS in user_input:
            data = {
                CONF_MODE: MODE_ADVANCED,
                CONF_EXTRAS: user_input[CONF_EXTRAS],
                CONF_ALLOW_WRITE: allow,
            }
            data[CONF_CONTROLS] = user_input.get(
                CONF_CONTROLS, self.config_entry.options.get(
                    CONF_CONTROLS, default_control_keys(MODE_ADVANCED))
            )
            return self.async_create_entry(data=data)

        runtime = getattr(self.config_entry, "runtime_data", None)
        if runtime is not None and not runtime.has_discovered_menu:
            try:
                await runtime.async_discover_menu()
            except Exception as err:  # noqa: BLE001
                _LOGGER.warning("Could not read 0x502B menu from heat pump: %s", err)

        model = self._model()
        reset = getattr(self, "_reset", False)
        opts = self.config_entry.options
        lang = ha_language(getattr(self, "hass", None))
        use_nl = lang == "nl"
        has_disc = runtime is not None and runtime.has_discovered_menu

        def _curated_label(name_en: str, name_nl: str, code: str) -> str:
            name = name_nl if use_nl else name_en
            return f"{name} ({code})" if code else name

        extra_options: list[SelectOptionDict] = [
            SelectOptionDict(value=e.key, label=_curated_label(e.name, e.name_nl, e.code))
            for e in extras_for_model(model)
        ] + [
            SelectOptionDict(value=k, label=name_nl if use_nl else name_en)
            for k, (name_en, name_nl, _sel, _bases) in TIME_PROGRAMS.items()
        ]
        if has_disc:
            extra_options += [
                SelectOptionDict(
                    value=e.key,
                    label=format_generated_label(e.code, e.name_nl if use_nl else e.name, e.index),
                )
                for e in runtime.discovered_extras
            ]
        avail_set = {opt["value"] for opt in extra_options}
        saved = None if reset else opts.get(CONF_EXTRAS)
        placeholder = " (niet geladen)" if use_nl else " (not loaded)"
        if not has_disc and saved:
            for k in saved:
                if isinstance(k, str) and k.startswith("r_") and k not in avail_set:
                    extra_options.append(SelectOptionDict(value=k, label=f"{k}{placeholder}"))
                    avail_set.add(k)
        chosen = [k for k in (saved or default_keys(MODE_ADVANCED)) if k in avail_set]
        schema: dict = {
            vol.Optional(CONF_EXTRAS, default=chosen): SelectSelector(SelectSelectorConfig(
                options=extra_options,
                multiple=True,
                mode=SelectSelectorMode.DROPDOWN,
            )),
        }
        if allow:
            extra_ctls = (
                list(runtime.discovered_controls)
                if has_disc
                else (list(MENU_CONTROLS) if model in MENU_MODELS else [])
            )
            controls = list(CONTROLS) + extra_ctls
            ctl_options = [
                SelectOptionDict(
                    value=c.key,
                    label=(
                        format_generated_label(c.code, c.name_nl if use_nl else c.name, c.index)
                        if c.generated
                        else _curated_label(c.name, c.name_nl, c.code)
                    ),
                )
                for c in controls
            ]
            ctl_set = {c.key for c in controls}
            saved_c = None if reset else opts.get(CONF_CONTROLS)
            if not has_disc and saved_c:
                for k in saved_c:
                    if isinstance(k, str) and k.startswith("m_") and k not in ctl_set:
                        ctl_options.append(SelectOptionDict(value=k, label=f"{k}{placeholder}"))
                        ctl_set.add(k)
            chosen_c = [k for k in (saved_c or default_control_keys(MODE_ADVANCED)) if k in ctl_set]
            schema[vol.Optional(CONF_CONTROLS, default=chosen_c)] = SelectSelector(
                SelectSelectorConfig(options=ctl_options, multiple=True,
                                     mode=SelectSelectorMode.DROPDOWN)
            )
        return self.async_show_form(step_id="advanced", data_schema=vol.Schema(schema))
