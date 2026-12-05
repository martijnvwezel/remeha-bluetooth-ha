"""Constants for the Remeha Bluetooth (BDR Thermea EHC/CU) integration."""

DOMAIN = "remeha_bluetooth"
CONF_PIN = "pin"
CONF_SERIAL = "serial"
CONF_MODEL = "model"

# Advertised BLE name prefixes for BDR Thermea / Remeha onboard BLE modules
NAME_PREFIX = "EHC-"
NAME_PREFIXES = ("EHC-", "CU-")
# BLE Company ID 0x4442 ("BD") + payload 0x52 ("R") = "BDR"
BDR_MANUFACTURER_ID = 17474

UPDATE_INTERVAL_S = 30

CONF_MODE = "mode"
CONF_EXTRAS = "extras"
MODE_SIMPLE = "simple"
MODE_ADVANCED = "advanced"

MODEL_NAMES: dict[str, str] = {
    "EHC-04": "Eria Tower (EHC-04)",
    "EHC-05": "Heat pump (EHC-05)",
    "EHC-06": "Mercuria Ace (EHC-06)",
    "EHC-07": "Elga Ace (EHC-07)",
    "EHC-08": "Mercuria Ace (EHC-08)",
    "EHC-09": "Heat pump (EHC-09)",
    "EHC-12": "Elga Ace (EHC-12)",
    "EHC-14": "Confida / Effenca (EHC-14)",
    "EHC-15": "Elga Ace (EHC-15)",
    "EHC-16": "Confida (EHC-16)",
    "CU-08": "Calenta Ace (CU-08)",
    "CU-09": "Tzerra Ace (CU-09)",
}
