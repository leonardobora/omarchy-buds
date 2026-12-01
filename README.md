# Buds for Omarchy

Xiaomi / Redmi earbuds in the Omarchy bar: battery for each earbud and the case,
noise control, and the EQ preset — read over the vendor's own RFCOMM protocol.
No phone app, no cloud, no `org.bluez.Battery1` (these earbuds never expose it).

Confirmed on hardware: **Redmi Buds 6 Pro** (Airoha, VID `0x2717`, PID `0x509e`).
Other Xiaomi/Redmi models that speak the same RCSP-over-`fd2d` protocol are
likely to work; reports welcome.

## Install

```bash
omarchy plugin add https://github.com/leonardobora/omarchy-buds --enable
```

Then put it where you want it:

```bash
omarchy bar put io.github.leonardobora.buds --after omarchy.audio
```

The widget only appears while the earbuds are connected. Connection state is
polled over D-Bus every 3 s; the control channel is only opened for a full read.

## What it shows

| Bar | Panel |
|---|---|
| one earbuds glyph, nothing else | `L 90%  R 95%  case 40%` (case only while docked) |
| | noise control: off / cancelling / transparency |
| | EQ preset: balanced / vocal / bass / treble / volume |

Both rows are toggle buttons: the active one is outlined and filled. Values are
read from the earbuds, not guessed, and a write is confirmed by reading the
config back.

## How it works

Redmi/Xiaomi earbuds serve a vendor control service on classic Bluetooth
(RFCOMM). The widget's Python bridge opens that channel, runs the SAFER+
challenge/response **in both directions**, reads `GetTargetInfo` (attribute 7 is
`[left, right, case]`, bit 7 = charging, `0xFF` = no reading), then closes the
channel again — one session per read, so the phone's companion app can have it
the rest of the time.

Discovery does not trust the device name. A paired device qualifies when its own
SDP offers the Xiaomi vendor service (`0000fd2d-…`); the first successful read
caches the address and the vendor id the device reports. `REDMI_BUDS_MAC` (or
`--mac`) overrides it.

Noise control is **not** a config write: `SET_TARGET_INFO` (`0x08`) attribute 4
carries the mode (`02 04 <mode>`). Writing config `0x0B` stores the new value and
reads back correctly while the DSP never switches — an easy trap to fall into.

Protocol details, byte for byte, in [`docs/PROTOCOL.md`](docs/PROTOCOL.md).

## Troubleshooting

**The earbuds do not appear in a scan.** They only advertise right after a pairing
reset (both buds in the case, lid open, hold the case button until the LED changes
pattern). A unit that still holds a link key for this host does not advertise at
all — it beacons a resolvable private address and waits to be called, and since the
host's key is gone, nobody calls.

**Pairing from a script fails with `org.bluez.Error.AuthenticationCanceled`.**
`bluetoothctl pair` run without a TTY has nowhere to answer the prompt, so BlueZ
cancels. Use the agent that ships here:

```bash
python3 tools/pair-agent.py 54:84:50:0B:78:F8 --wait 180
```

It registers a real `org.bluez.Agent1`, auto-accepts the numeric comparison, then
pairs, trusts and connects.

**Battery reads but the EQ/noise rows stay empty.** One id per request: this
firmware answers only the first id of a multi-id `GET_DEVICE_CONFIG`, so a full
read costs ~2 s per id. The bar poll only asks for battery; the configs are read
when the panel opens.

**Nothing reads and the channel answers `ECONNREFUSED`.** Another host holds the
control channel. The earbuds serve it to one host at a time — turn the phone's
Bluetooth off once and it opens, even while LDAC is streaming.

## Requirements

- BlueZ with the earbuds paired (pair them with `bluetoothctl` once)
- `python3-dbus`, `python3-gobject` (both ship with an Omarchy install)
- The earbuds connected to this machine. They serve the control channel to one
  host at a time: if the phone's companion app holds it, the channel refuses and
  the panel says so.

## License

AGPL-3.0-or-later. The SAFER+ transform follows the implementation published in
[`ncr/omarchy-headphones`](https://github.com/ncr/omarchy-headphones)
(`redmi-bridge`), which derives from
[Gadgetbridge](https://codeberg.org/Freeyourgadget/Gadgetbridge) under AGPL-3.0;
credit to both, and to
[`creeperkafasi/redmi-buds-linux`](https://github.com/creeperkafasi/redmi-buds-linux)
for the config-ID catalogue that made the noise-control and EQ paths obvious.
