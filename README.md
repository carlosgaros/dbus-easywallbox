# dbus-easywallbox

A direct Bluetooth LE driver that exposes an easyWallbox charger as a native **Victron Venus OS EV charger**. It uses BlueZ and D-Bus already present on Venus OS; no ESP32 bridge or pip packages are needed.

[Polska instrukcja](README.pl.md) · [License](LICENSE) · [Known limitations](#known-limitations)

```mermaid
flowchart LR
    E[easyWallbox EV charger] <-->|Encrypted BLE| D[dbus-easywallbox]
    M[Grid meter: L3 power and voltage] -->|D-Bus| D
    D <-->|com.victronenergy.evcharger| V[Original Venus OS EV menu]
```

**The EV menu is the original Victron interface.** This project provides the data and control service behind it, not replacement GUI files.

## Features

- Encrypted BLE pairing, authentication, automatic reconnect and stale-data invalidation.
- Charging power/current, state, current limit, CP diagnostics and energy/time counters.
- Manual charging-current control, 6–32 A with safety-limit checks and readback verification.
- Native START/STOP, with explicit handling of the firmware limitation below.
- Auto regulation using **L3 surplus only**, with a **1.8 kW minimum** supplemented from the grid.
- Single-phase load assigned to L3; example position is AC-in, on the grid side.
- Runit supervision, rotating logs, and boot setup through `/data/rc.local`.

Tested on **MultiPlus GX, Venus OS 3.81, Python 3.12 and easyWallbox firmware 1.2.66**. Monitoring and manual current changes were tested on hardware. Solar calculations were unit-tested and checked against live meter data; behavior under changing daytime PV still needs observation.

## Installation

The example is intentionally configured for a **single-phase charger on L3, AC-in**. Configure your real topology and limits; Auto currently supports this topology only.

1. Copy the project to `/data/dbus-easywallbox` on the GX device.
2. Copy `config.example.json` to `config.json` and edit the placeholders.
3. Use your charger MAC, QR `P:` pairing PIN and QR `A:` authentication PIN. Keep codes as strings.
4. Set `solar_grid_service` to the actual **grid meter D-Bus service** exposing `/Ac/L3/Power`, `/Ac/L3/Voltage`, `/Connected` and `/UpdateIndex`.
5. Disconnect any PC/phone BLE controller, then run:

```sh
cd /data/dbus-easywallbox
chmod +x install.sh run log-run
./install.sh
```

The installer backs up `rc.local` before adding its own boot line. Configuration has mode 600. No charger-control command is sent by installation; the driver starts in Manual mode.

The default D-Bus service is `com.victronenergy.evcharger.easywallbox_ble`. `service_suffix` and `device_instance` can be changed to avoid conflicts with another installation. Use a suffix containing letters, digits and underscores, beginning with a letter.

## Auto mode: L3 surplus with a grid-supported minimum

Select **Auto** in the original EV menu. Positive grid power means import; negative power means export.

```text
L3 charging budget = existing EV power − L3 grid import − 100 W reserve
requested power = max(1800 W, L3 charging budget)
```

Adding existing EV power back prevents counting the charging load twice. L1, L2 and the three-phase total do not participate. Current is calculated from L3 voltage, limited to 32 A, the configured maximum and the charger's safety limit. Around 230 V, the floor is approximately 7.9 A.

Low PV does **not** send STOP: the missing power is supplied from the grid. If the meter is missing or stale, Auto uses the minimum instead of increasing from untrusted surplus data. A 0.5 A adjustment threshold and 15-second settling interval reduce oscillation; short import/export deviations are possible.

Auto does not force the vehicle to draw power when it is full or otherwise refuses charging. User STOP disarms Auto; Start rearms it. An unconfirmed automatic command blocks further automatic attempts until Manual/Auto is selected again. **After a driver restart, mode returns to Manual.** Scheduled mode is not implemented.

Diagnostics are under `/Diagnostics/Solar/*`. In Manual mode, the calculated Auto target is visible for observation but does not control current.

## Known limitations

### Native STOP can require physically reconnecting the cable

On tested firmware **1.2.66**, STOP pauses charging but START only echoes its command and does not resume the same session. The manufacturer's app has the same behavior. Disconnecting and reconnecting the vehicle cable is required on the tested unit.

No FORCE START command has been verified. A brief DPM flag `0 → 1 → 0` test also failed to restore the session. The driver therefore does not expose experimental DPM controls or assume STOP is a reversible pause. The documented DPM-zero workaround requires an installed, enabled DPM sensor; this driver does not emulate one.

### Energy is calculated by this driver

Session energy/time and total energy are integrated from consecutive fresh BLE samples, not read from a verified lifetime energy register. Totals begin with driver installation and do not fill offline gaps. State is saved periodically. A long confirmed cable disconnect starts a new session. Original charger history is not imported.

### Native GUI layout

Venus OS places its EVCS tile on the right. `/Position=1` means AC-in; it does not mean AC-out simply because of the tile's screen position. The example publishes EV power/current on L3 while retaining one-phase hardware identity. Older GUI versions may show incomplete per-phase detail even though the L3 D-Bus measurements and total power are correct.

## Operations

```sh
tail -n 40 /data/log/dbus-easywallbox/current
dbus -y com.victronenergy.evcharger.easywallbox_ble /Connected GetValue
dbus -y com.victronenergy.evcharger.easywallbox_ble /Diagnostics/CommandState GetValue
svc -t /service/dbus-easywallbox   # restart driver
svc -d /service/dbus-easywallbox   # stop driver, not a charging STOP command
svc -u /service/dbus-easywallbox   # start driver
```

Service files live in `/data/dbus-easywallbox`, the supervised link in `/service`, and rotated logs in `/data/log/dbus-easywallbox`. Reboot autostart is configured; a full GX reboot has not been used as a hardware test.

## Tests and contributions

The pure protocol and policy tests run on a regular PC without Venus OS libraries:

```sh
python -m unittest discover -p 'test_*.py' -v
```

Fifteen tests cover framing, telemetry, current validation, energy continuity and solar calculations. Do not publish `config.json`, logs, charger QR codes or installation identifiers when reporting an issue. Hardware reports should include firmware version, model, observed behavior and redacted replies.

## Support the project

If this project helps you, you can [🍺 buy me a beer](https://paypal.me/carlosgaros) via PayPal. Thank you for supporting further development!

## Acknowledgements

BLE protocol research: [mihaistana/easywallbox](https://github.com/mihaistana/easywallbox) and [paolofaz/Easywallbox---Esphome](https://github.com/paolofaz/Easywallbox---Esphome). Native EV paths and status values: [Victron gui-v2](https://github.com/victronenergy/gui-v2). See [NOTICE](NOTICE).

Community software, independent of Victron Energy and the charger manufacturer. The driver does not replace electrical protection or the charger's hardware safety configuration.

For a Windows desktop monitor and controller, see the companion [EasyWallbox Studio](https://github.com/carlosgaros/easywallbox-studio). Use one BLE controller at a time.
