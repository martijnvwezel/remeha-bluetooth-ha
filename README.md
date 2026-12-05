# Remeha Bluetooth (unofficial)

> Community project. Not made, endorsed or supported by Remeha / BDR Thermea.
> "Remeha" is used only to say which heat pumps this works with.

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=martijnvwezel&repository=remeha-bluetooth-ha&category=integration)

Read your Remeha heat pump (Confida, Elga Ace, Eria, R290 ...) in Home Assistant
through the Bluetooth module (`EHC-07`, `EHC-16`, ...) that is already in the heat pump.
No cloud, no account, no extra hardware. You only need the **6-digit PIN** on the
sticker of the Bluetooth module.

You get: **what it is doing right now** (heating, hot water, standby, defrost ...), **COP** (now and average since installation), outdoor / flow / return / hot water temperatures, water pressure,
**electrical power** + **heat output** right now (kW), and **electricity used** + **heat delivered**
(kWh, works in the Energy dashboard). Want more? Switch to **Advanced** and tick from ~55 datapoints.

<img src="docs/sensors.png" width="320" alt="Heat pump sensors in Home Assistant">

## Install (5 minutes)

1. Home Assistant must be **close to the heat pump** and have Bluetooth
   (built-in Bluetooth or a USB Bluetooth stick on the Home Assistant machine).
2. Get the integration:
   - **Home Assistant 2026.11 or newer**: Settings → **Marketplace** → *Add from link* →
     `https://github.com/martijnvwezel/remeha-bluetooth-ha` → *Add* (connect GitHub when asked),
     then open **Remeha Bluetooth** → *Install*.
   - **Older versions**: install [HACS](https://hacs.xyz), click the **Open in HACS** button above
     (or HACS → ⋮ → *Custom repositories* → the link above, type *Integration*), then *Download*.
3. Restart Home Assistant.
4. Settings → Devices & services. Your heat pump shows up under **Discovered**
   (named `EHC-07_...`, `EHC-16_...`, etc.). Click **Add**.
5. Type the PIN from the sticker → **Submit**. Wait up to a minute. Done:
   a device **Heat pump** with sensors like `sensor.heat_pump_cop`.

New versions show up under Settings → Updates.

Manual install? Copy the folder `custom_components/remeha_bluetooth` into
`/config/custom_components/` and restart.

## Track the heat pump in the Energy dashboard

See exactly how much electricity the heat pump uses, next to your other devices:

1. Settings → Dashboards → **Energy** (or open the Energy dashboard → ⋮ → *Energy settings*).
2. Under **Individual devices** click **Add device**.
3. Pick **Heat pump Electricity used total** → *Save*.

Bars appear from the next full hour. Want the split between heating and hot water?
Also add **Electricity used heating** and **Electricity used hot water**, and set
*Upstream device* of both to **Electricity used total**, so nothing is counted twice.

The heat delivered sensors show how much heat you got for that electricity:
heat delivered ÷ electricity used = your average COP (also shown as *Average COP (SPF)*).

## Simple or Advanced

Settings → Devices & services → **Remeha Bluetooth** → ⚙️ (Configure):

- **Simple** (default): the standard set above. Enough for most people.
- **Advanced**: a list of all supported datapoints for your controller with the code from the Remeha app.
  Tick what you want, for example compressor frequency and current, compressor running,
  defrosting, pump speed, water flow, room temperature, compressor/refrigerant
  temperatures, operating hours and starts, hybrid COP threshold, backup energy,
  seasonal efficiency and the heating curve settings (read only).

<img src="docs/options-mode.png" width="320" alt="Choose Simple or Advanced"> <img src="docs/options-advanced.png" width="320" alt="Advanced: tick the datapoints you want">

Datapoints are read in batches over Bluetooth every 30 s. Items you untick
are removed from Home Assistant. The list lives in
[`catalog.py`](custom_components/remeha_bluetooth/catalog.py). To add one, add a line there and
run `python3 tools/gen_translations.py`.

Thanks to [esphome-remeha-confida](https://github.com/mcc-tweakers/esphome-remeha-confida)
and [esphome-bdr-ble](https://github.com/d-lebed/esphome-bdr-ble) for documenting
the protocol and object indices.

## Nederlands, kort

Zet Home Assistant (met Bluetooth) in de buurt van de warmtepomp, installeer deze
integratie via *Instellingen → Marketplace → Toevoegen via link* (of HACS op oudere versies), herstart, en klik bij *Instellingen → Apparaten & diensten*
op **Toevoegen** bij `EHC-07_...` / `EHC-16_...`. Vul de 6-cijferige pincode van de sticker in. Klaar.

Stroomverbruik volgen: *Energie-instellingen → Individuele apparaten → Apparaat toevoegen*
→ kies **Heat pump Electricity used total**.

Meer zien? *Remeha Bluetooth → ⚙️ Configureren → Geavanceerd* en vink aan wat je wilt
(compressorfrequentie, ontdooien, debiet, draaiuren, stooklijn ...).

## Problems

| Message | What to do |
|---|---|
| *No module found* | Home Assistant is too far away, or Bluetooth is off. |
| *Module refused this PIN* | Check the sticker; wait 1 minute (module locks after a wrong PIN). |
| *Could not connect* | Close the Remeha app on phones nearby (only one connection at a time). |

Only one device can be connected to the module at a time: while Home Assistant is
connected, the Remeha app can't connect.

## Status

**Status** shows what the heat pump is doing (the AM012 code from the Remeha app):
*Heating*, *Hot water*, *Heat demand*, *Standby*, *Pump post-run*, *Frost protection* ...
**Sub status** (diagnostic) gives the detail, e.g. *Normal internal setpoint* or *Defrost with HP*.
Handy for automations, like "notify when it starts making hot water".

## How it works

See [`spec_folder/SPEC.md`](spec_folder/SPEC.md). In short: BLE bonding with the PIN,
two fixed challenge/response handshakes, then batched `GetList` (`0x08`) reads of
standard CANopen objects every 30 s.

Verified live on a Confida (`EHC-16`) and an Elga Ace (`EHC-07`). Please open an issue
if a value looks wrong on another model.

## Development

```
pip install pytest-homeassistant-custom-component
pytest                        # flow + sensor + protocol tests with a fake gateway
python3 tools/try_client.py   # talk to a real module from a Linux laptop
```

## Support

[!["Buy Me A Coffee"](https://www.buymeacoffee.com/assets/img/custom_images/orange_img.png)](https://www.buymeacoffee.com/muino)

MIT licensed. Not affiliated with Remeha / BDR Thermea.
