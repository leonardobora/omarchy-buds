#!/usr/bin/env python3
"""Pair + trust + connect a Bluetooth device with a real BlueZ agent.

`bluetoothctl pair` from a script has no TTY: the pairing prompt goes nowhere and
BlueZ cancels the attempt (`org.bluez.Error.AuthenticationCanceled`). This
registers a proper org.bluez.Agent1 that auto-accepts Just Works and the numeric
comparison, so pairing works headless.

Usage: pair_agent.py [MAC] [--name-contains TEXT] [--wait SECONDS]
"""
import sys
import time

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

AGENT_PATH = "/io/github/bora/bluezagent"


class Agent(dbus.service.Object):
    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Release(self):
        print("  agent: Release")

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def DisplayPinCode(self, device, pincode):
        print(f"  agent: DisplayPinCode {pincode}")

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="s")
    def RequestPinCode(self, device):
        return "0000"

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="u")
    def RequestPasskey(self, device):
        return dbus.UInt32(0)

    @dbus.service.method("org.bluez.Agent1", in_signature="ouq", out_signature="")
    def DisplayPasskey(self, device, passkey, entered):
        print(f"  agent: DisplayPasskey {passkey}")

    @dbus.service.method("org.bluez.Agent1", in_signature="ou", out_signature="")
    def RequestConfirmation(self, device, passkey):
        print(f"  agent: auto-aceitando confirmação {passkey}")

    @dbus.service.method("org.bluez.Agent1", in_signature="o", out_signature="")
    def RequestAuthorization(self, device):
        print("  agent: autorizando")

    @dbus.service.method("org.bluez.Agent1", in_signature="os", out_signature="")
    def AuthorizeService(self, device, uuid):
        print(f"  agent: autorizando serviço {uuid}")

    @dbus.service.method("org.bluez.Agent1", in_signature="", out_signature="")
    def Cancel(self):
        print("  agent: Cancel")


def find_device(bus, mac, name_contains, wait):
    """Endereço do Device1 que casa com MAC ou nome, esperando até `wait` s."""
    manager = dbus.Interface(bus.get_object("org.bluez", "/"),
                             "org.freedesktop.DBus.ObjectManager")
    adapter = dbus.Interface(bus.get_object("org.bluez", "/org/bluez/hci0"),
                             "org.bluez.Adapter1")
    deadline = time.time() + wait
    started = False
    while time.time() < deadline:
        for path, ifaces in manager.GetManagedObjects().items():
            dev = ifaces.get("org.bluez.Device1")
            if not dev:
                continue
            name = str(dev.get("Alias") or dev.get("Name") or "")
            if (mac and str(dev["Address"]).upper() == mac.upper()) or \
               (name_contains and name_contains.lower() in name.lower()):
                return str(dev["Address"]), name
        if not started:
            try:
                adapter.SetDiscoveryFilter({"Transport": dbus.String("auto")})
                adapter.StartDiscovery()
                started = True
                print("  procurando…")
            except dbus.DBusException:
                pass
        time.sleep(1)
    return None, None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mac = args[0] if args else None
    name_contains = None
    wait = 90
    for i, a in enumerate(sys.argv):
        if a == "--name-contains" and i + 1 < len(sys.argv):
            name_contains = sys.argv[i + 1]
        if a == "--wait" and i + 1 < len(sys.argv):
            wait = int(sys.argv[i + 1])

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    Agent(bus, AGENT_PATH)
    manager = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"),
                             "org.bluez.AgentManager1")
    manager.RegisterAgent(AGENT_PATH, "KeyboardDisplay")
    manager.RequestDefaultAgent(AGENT_PATH)
    print("agente registrado")

    address, name = find_device(bus, mac, name_contains, wait)
    if not address:
        print("não apareceu no scan")
        return 1
    print(f"alvo: {name} ({address})")

    dev = dbus.Interface(bus.get_object("org.bluez",
                                        "/org/bluez/hci0/dev_" + address.replace(":", "_")),
                         "org.bluez.Device1")
    props = dbus.Interface(bus.get_object("org.bluez",
                                          "/org/bluez/hci0/dev_" + address.replace(":", "_")),
                           "org.freedesktop.DBus.Properties")
    try:
        dev.Pair()
        print("pair: ok")
    except dbus.DBusException as e:
        print("pair falhou:", e.get_dbus_message())
        if "AlreadyExists" not in e.get_dbus_name():
            return 2
    try:
        props.Set("org.bluez.Device1", "Trusted", dbus.Boolean(True))
        print("trusted: ok")
    except dbus.DBusException as e:
        print("trust falhou:", e.get_dbus_message())
    try:
        dev.Connect()
        print("connect: ok")
    except dbus.DBusException as e:
        print("connect falhou:", e.get_dbus_message())
    return 0


if __name__ == "__main__":
    sys.exit(main())
