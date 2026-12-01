# Redmi / Xiaomi earbuds control protocol

Measured on a **Redmi Buds 6 Pro** (Airoha, VID `0x2717`, PID `0x509e`,
addresses redacted) on Linux/BlueZ 5.87, from a session that also works on the
vendor app's documented opcodes for the Buds 5 / 6 Lite / 6 Play family.

Everything below was observed on the wire. Nothing is guessed: a frame in this
document either appears in `bridge.py`/`buds.py` or was answered by the device.

## Transport

Classic Bluetooth RFCOMM. The service is advertised in the device's own SDP as
`0000fd2d-0000-1000-8000-00805f9b34fb`. **The channel number is per device** —
read it from SDP, do not hardcode it:

| Device | `fd2d` channel |
|---|---|
| Redmi Buds 6 Pro (Airoha) | 24 |
| Redmi Buds 6 Lite | 29 |
| Redmi Buds 6 Play | 6 |

Other vendor services on the same unit, for reference:

| Service | UUID | Channel |
|---|---|---|
| Airoha app | `00000000-0000-0000-0099-aabbccddeeff` | 21 |
| Fast Pair | `df21fe2c-2515-4fdb-8886-f12c4d67927c` | 23 |
| Xiaomi notify | `0000ff01-…` | 8 |
| HFP / HSP | `0x111e` / `0x1108` | 1 / 2 |

**The `fd2d` record is not always there.** After a factory reset and re-pair, one
6 Pro dropped the `fd2d` record from SDP entirely — neither the public browse group
(`0x1002`) nor a `0x0100` pattern lists it — while the channel **24** kept working.
Service discovery is therefore a hint, not a requirement: probe the known channels
(24 / 29 / 6) and keep the one whose SAFER+ handshake completes.

`sdptool` is not installed on current Arch and `/var/lib/bluetooth` is
root-only, so `sdp_probe.py` speaks SDP itself: L2CAP PSM 1,
`ServiceSearchAttributeRequest`, browse group `0x1002`, attribute range
`0x0000-0xFFFF` encoded as a **uint32** (`0A 00 00 FF FF`). A 128-bit UUID
search pattern is rejected by these earbuds with `SDP_INVALID_SYNTAX` (error
`0x0003`), so browsing the public group is the reliable route.

### Connecting the channel

BlueZ's `ProfileManager1` + `Device1.ConnectProfile(fd2d)` did **not** work on
this firmware: it returns `br-connection-create-socket` (or
`br-connection-refused`) even though the service is advertised. Connecting to
the numeric channel works:

```python
s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                  socket.BTPROTO_RFCOMM)
s.connect((mac, 24))
```

A channel that was just closed stays `EBUSY` for a few seconds. Retry on
`errno 16` and serialise sessions with `flock`; the lock handle must be kept
alive for the whole process, otherwise garbage collection releases it and two
clients race into the channel.

## Frame

```
FE DC BA | flags | opcode | len u16 BE | payload[len] | EF
```

- `flags`: `0x80` command, `0x40` wants a response, `0x04` app id of the vendor
  app. Commands are `C0`–`C7`, responses `04`, notifications `C7`.
- Command payload: `sn | params`. Response payload: `status | sn | data`.
- `status`: 0 ok, 1 fail, 3 busy, 7 parameter error, 9 not supported.
- Command frames have **no status byte** — offsets differ between the two
  directions by one. Slicing a challenge with the response offsets produces a
  15-byte key and a `IndexError` in the transform; that is how this was found.

## Authentication

SAFER+ (Bluetooth `Ar'`/E1), challenge/response, **in both directions**:

```
host -> buds : C4 50 <sn> 01 <challenge[16]>
buds -> host : 04 50 00 <sn> 01 <response[16]>
host -> buds : C4 51 <sn> 01 00
buds -> host : 04 51 00 <sn> 01
buds -> host : C0 50 00 <sn> 01 <challenge[16]>      # their own challenge
host -> buds : 04 50 00 <sn> 01 <response[16]>
host -> buds : C4 51 <sn> 01 00
```

The earbuds repeat their own `C0 50` every ~2 s until it is answered, and
without a completed exchange the channel is **silent** — not refused. That is
the single most misleading failure mode of this protocol: a silent channel looks
like the wrong channel.

The transform (`client.py::auth_response`) uses the SAFER+ key schedule with
the fixed 16-byte block `11 22 33 33 22 11 11 22 33 33 22 11 11 22 33 33`, 8
rounds, `keys[16]` from a 16-round expansion of `challenge` with
`challenge[15] ^= 0x06`.

## Reading

`GET_TARGET_INFO` — opcode `0x02`, params `FF FF FF FF`. Response data is a TLV
list `len(u8) | type(u8) | value[len-1]`:

| Type | Meaning | Seen on the 6 Pro |
|---|---|---|
| 0 | device name | `Redmi Buds 6 Pro` |
| 1 | firmware | `13 95 13 95` |
| 3 | VID / PID | `27 17 50 9e` |
| 7 | batteries | `5a 5f ff` = left 90 %, right 95 %, case unknown |

Battery byte: `percent = v & 0x7F`, `charging = v & 0x80`, `0xFF` = no reading.
Order is `[left, right, case]`. The case only reports while the earbuds sit in
it; `FF` while they are being worn is normal, not a failed read.

## Device config

- `GET_DEVICE_CONFIG` — `0xF3`, params: `id u16 BE`. Reply carries a config
  `len(u8) | id(u16 BE) | value`.
- `SET_DEVICE_CONFIG` — `0xF2`, params: `len(u8) | id u16 BE | value`. Reply is
  `0xF2` with `status`.
- `NOTIFY_DEVICE_CONFIG` — `0xF4`, sent by the earbuds on their own.

| Id | Meaning | Encoding |
|---|---|---|
| `0x0002` | gesture click set | triples `[setType, left, right]`; setType 4 single, 1 double, 2 triple, 3 long-press, 5 slide; actions 0 assistant, 1 play/pause, 2 previous, 3 next, 4/5 volume ±, 6 noise control, 8 none |
| `0x0007` | EQ preset | 0 balanced, 1 vocal, 5 bass, 6 treble, 7 volume |
| `0x000B` | noise mode + level | `[mode, level]`, 0 off, 1 cancelling, 2 transparency — **stored value only** |
| `0x0011` | noise mode | mirrors the active mode |

## Writing noise control

```
host -> buds : C4 08 <sn> 02 04 <mode>      # SET_TARGET_INFO, attribute 4
buds -> host : 04 08 00 <sn>
```

Writing config `0x0B` stores the mode, the read-back agrees, and **the DSP never
switches**. Only the `0x08` attribute above moves the audio path; the firmware
then mirrors it into config `0x0B` by itself. Verified by ear and by read-back
on the 6 Pro.

## Known limitations

- The control channel is served to one host at a time. With the phone's
  companion app holding it, every vendor channel returns `ECONNREFUSED` —
  including the HID profile that BlueZ itself tries. Turn the phone's Bluetooth
  off once and the channel opens, even while LDAC is streaming.
- Gesture remapping (writing `0x0002`) is mapped but not implemented in the
  widget.
