#!/usr/bin/env python3
"""JSON bridge between the Omarchy bar widget and Xiaomi/Redmi earbuds.

One JSON line on stdout per read; one command per line on stdin (watch mode).

  {"connected":true,"left":90,"right":95,"case":null,"charging":[],
   "noise":2,"eq":5,"gestures":[[4,8,8],...],"name":"Redmi Buds 6 Pro",
   "channel":24}

The buds' control channel is a vendor RFCOMM service. A session is opened,
authenticated (SAFER+ both ways), read from, and closed again, so the channel is
never held while the phone's own companion app wants it.

Discovery does not trust the device name: a paired device is accepted when its
own SDP offers the Xiaomi vendor service, and the first successful read caches
the address together with the Xiaomi vendor id the device reports.

Modes:
  --status        cheap BlueZ-only connection state (no RFCOMM session)
  --once          full read, one JSON line
  --set-noise N   ANC/ambient mode: 0 off, 1 noise cancelling, 2 transparency
  --set-eq N      EQ preset: 0 balanced, 1 vocal, 5 bass, 6 treble, 7 volume
  --mac ADDR      override the discovered address (or set REDMI_BUDS_MAC)
"""
import fcntl
import json
import os
import socket
import struct
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sdp_probe  # noqa: E402
from buds import Buds  # noqa: E402

VENDOR_UUID = "fd2d00001000800000805f9b34fb"
XIAOMI_VID = 0x2717
NAME_HINTS = ("redmi buds", "xiaomi buds")
CACHE_DIR = os.path.expanduser("~/.cache/omarchy-buds")
CACHE_FILE = os.path.join(CACHE_DIR, "device.json")
CANDIDATE_CHANNELS = (24, 29, 6)   # 6 Pro, 6 Lite, 6 Play
FALLBACK_CHANNEL = CANDIDATE_CHANNELS[0]
POLL_SECONDS = 20
CFG_EQ = 0x0007
CFG_GESTURES = 0x0002
CFG_NOISE = 0x000B

OUT = sys.stdout  # JSON goes here; everything else is diagnostics -> stderr
LOCK = None       # flock handle, kept alive for the whole session


def emit(obj):
    OUT.write(json.dumps(obj, separators=(",", ":")) + "\n")
    OUT.flush()


# ---------------------------------------------------------------- discovery

def paired_devices():
    """[(address, alias, connected)] for every paired device BlueZ knows."""
    import dbus
    bus = dbus.SystemBus()
    manager = dbus.Interface(bus.get_object("org.bluez", "/"),
                             "org.freedesktop.DBus.ObjectManager")
    out = []
    for _path, ifaces in manager.GetManagedObjects().items():
        if "org.bluez.Device1" not in ifaces:
            continue
        dev = ifaces["org.bluez.Device1"]
        if not bool(dev.get("Paired")):
            continue
        name = str(dev.get("Alias") or dev.get("Name") or "")
        out.append((str(dev["Address"]), name, bool(dev.get("Connected"))))
    return out


def load_cache():
    try:
        with open(CACHE_FILE) as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(**fields):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        data = load_cache()
        data.update({k: v for k, v in fields.items() if v})
        tmp = CACHE_FILE + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(data, handle)
        os.replace(tmp, CACHE_FILE)
    except OSError:
        pass


def vendor_service(mac):
    """(has_vendor_service, channel) read from the device's own SDP."""
    try:
        for record in sdp_probe.records(mac):
            info = sdp_probe.describe(record)
            classes = "".join(str(c) for c in info["classes"]).replace("-", "")
            if VENDOR_UUID in classes.lower() and info["channels"]:
                return True, info["channels"][0]
    except Exception:
        pass
    return False, None


def resolve(deep=True):
    """(address, name, connected) of the earbuds, or (None, None, False)."""
    override = os.environ.get("REDMI_BUDS_MAC")
    for index, arg in enumerate(sys.argv):
        if arg == "--mac" and index + 1 < len(sys.argv):
            override = sys.argv[index + 1]

    devices = paired_devices()
    by_mac = {mac.upper(): (mac, name, conn) for mac, name, conn in devices}

    if override:
        return by_mac.get(override.upper(), (override, "", False))

    cached = load_cache().get("mac")
    if cached and cached.upper() in by_mac:
        mac, name, connected = by_mac[cached.upper()]
        if connected or not deep:
            return mac, name, connected

    # SDP is the real signature: only these earbuds expose the vendor service
    if deep:
        for mac, name, connected in devices:
            if not connected:
                continue
            found, _ = vendor_service(mac)
            if found:
                return mac, name, True

    # SDP can be slow right after pairing: if a connected paired device looks
    # like ours, use it rather than reporting "not connected" and hiding the widget
    for mac, name, connected in devices:
        if connected and any(hint in name.lower() for hint in NAME_HINTS):
            found, channel = vendor_service(mac)
            if found and channel:
                save_cache(mac=mac, name=name, channel=channel)
            return mac, name, True

    # never open a channel on a name alone: name is a hint for --status only
    if not deep:
        for mac, name, connected in devices:
            if any(hint in name.lower() for hint in NAME_HINTS):
                return mac, name, connected
        if cached:
            return cached, load_cache().get("name") or "", False
    return None, None, False


def vendor_channels(mac):
    """Channels to try, best first.

    A factory-reset unit drops its `fd2d` record from SDP entirely while still
    serving the channel (observed on the 6 Pro after re-pairing), so SDP being
    silent proves nothing: probe the known channels and keep the one that
    authenticates.
    """
    found, channel = vendor_service(mac)
    ordered = []
    for candidate in (channel, load_cache().get("channel"), *CANDIDATE_CHANNELS):
        if candidate and candidate not in ordered:
            ordered.append(candidate)
    if found and channel:
        save_cache(channel=channel)
    return ordered


def vendor_channel(mac):
    return vendor_channels(mac)[0]


# ---------------------------------------------------------------- session

def gestures(raw):
    if not raw:
        return []
    return [[raw[i], raw[i + 1], raw[i + 2]] for i in range(0, len(raw) - 2, 3)]


def _read_session(mac, channel, full):
    b = Buds(mac, channel)
    b.connect()
    try:
        if not b.handshake():
            return None      # opened but silent: not this channel, try the next
        attrs = b.target_info(15) or {}
        out = {"connected": True}

        vid = attrs.get(3)
        if isinstance(vid, bytes) and len(vid) >= 2:
            out["vid"] = int.from_bytes(vid[:2], "big")
        raw = attrs.get(7)
        if raw and len(raw) >= 3:
            names = ("left", "right", "case")
            charging = []
            for name, byte in zip(names, raw):
                if byte == 0xFF:
                    continue
                level = byte & 0x7F
                if level > 100:
                    continue
                out[name] = level
                if byte & 0x80:
                    charging.append(name)
            out["charging"] = charging
        name = attrs.get(0)
        if isinstance(name, bytes):
            name = name.decode("utf-8", "replace").strip("\x00")
            out["name"] = name
        if out.get("vid") == XIAOMI_VID:
            save_cache(mac=mac, name=out.get("name"), channel=channel)
            out["channel"] = channel

        if full:
            # One id per request: this firmware answers only the first id of a
            # multi-id GET. ~2 s each, so only the panel pays for them.
            eq = b.config(CFG_EQ)
            if eq:
                out["eq"] = eq[0]
            noise = b.config(CFG_NOISE)
            if noise:
                out["noise"] = noise[0]
        return out
    finally:
        b.close()


def read_once(mac, channels, full=False):
    """Read from whichever channel answers the handshake; remember the winner."""
    last = None
    for channel in channels:
        try:
            out = _read_session(mac, channel, full)
        except Exception as error:   # EBUSY on a just-closed channel, refused, etc.
            last = error
            continue
        if out:
            return out
    if last is not None:
        raise last
    return {"connected": True, "error": "no channel answered the handshake"}


def apply(mac, channel, command):
    parts = command.split()
    if not parts:
        return {"ok": False, "error": "empty command"}
    b = Buds(mac, channel)
    b.connect()
    try:
        if not b.handshake():
            return {"ok": False, "error": "authentication failed"}
        if parts[0] == "noise" and len(parts) > 1:
            status = b.set_noise(int(parts[1]))
            return {"ok": status == 0, "noise": int(parts[1]), "status": status}
        if parts[0] == "eq" and len(parts) > 1:
            status = b.set_config(CFG_EQ, bytes([int(parts[1])]))
            return {"ok": status == 0, "eq": int(parts[1]), "status": status}
        return {"ok": False, "error": f"unknown command: {command}"}
    finally:
        b.close()


# ---------------------------------------------------------------- main

def take_lock():
    """One session at a time: overlapping RFCOMM clients hit EBUSY."""
    path = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"),
                        "omarchy-buds.lock")
    handle = open(path, "w")
    for _ in range(200):
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            time.sleep(0.1)
    return None


def main():
    global LOCK
    sys.stdout = sys.stderr

    if "--status" in sys.argv:
        mac, name, connected = resolve(deep=False)
        emit({"connected": bool(mac) and connected, "name": name or ""})
        return 0

    LOCK = take_lock()
    if LOCK is None:
        emit({"connected": False, "error": "control channel busy in another session"})
        return 1

    once = "--once" in sys.argv
    full = "--full" in sys.argv
    for flag, is_noise in (("--set-noise", True), ("--set-eq", False)):
        if flag in sys.argv:
            value = int(sys.argv[sys.argv.index(flag) + 1])
            mac, _, connected = resolve(deep=False)
            if not mac or not connected:
                emit({"ok": False, "error": "earbuds not connected"})
                return 1
            channel = vendor_channel(mac)
            if is_noise:
                b = Buds(mac, channel)
                b.connect()
                try:
                    b.handshake()
                    status = b.set_noise(value)
                finally:
                    b.close()
            else:
                status = apply(mac, channel, f"eq {value}").get("status")
            emit({"ok": status == 0, "status": status, "value": value})
            return 0

    pending = []
    pending_lock = threading.Lock()

    def stdin_loop():
        for line in sys.stdin:
            with pending_lock:
                pending.append(line.strip())

    threading.Thread(target=stdin_loop, daemon=True).start()

    while True:
        mac, name, connected = resolve(deep=True)
        if not mac:
            emit({"connected": False})
        elif not connected:
            emit({"connected": False, "name": name})
        else:
            try:
                emit(read_once(mac, vendor_channels(mac), full))
            except Exception as error:
                emit({"connected": True, "error": f"{type(error).__name__}: {error}"})
        if once:
            return 0
        deadline = time.time() + POLL_SECONDS
        while time.time() < deadline:
            time.sleep(0.5)
            with pending_lock:
                commands, pending[:] = list(pending), []
            for command in commands:
                if command == "refresh":
                    deadline = 0
                    break
                try:
                    result = apply(mac, vendor_channel(mac), command)
                except Exception as error:
                    result = {"ok": False, "error": str(error)}
                emit(result)


if __name__ == "__main__":
    sys.exit(main())
