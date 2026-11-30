#!/usr/bin/env python3
"""Canal de controle dos Redmi Buds via BlueZ Profile1 (sem root, sem pairing extra).

Tenta as duas UUIDs conhecidas: "miwear" (df21fe2c, geração 6 Pro/8) e o SPP
antigo da Xiaomi (fd2d, Buds 5 e anteriores). Faz o handshake SAFER+ e lê
GetTargetInfo (bateria L/R/case), config 7 (EQ) e config 11 (noise control).

Uso: /usr/bin/python3 client.py [--uuid miwear|fd2d] [--eq] [--anc] [--raw] [MAC]
"""
import json
import socket
import struct
import sys
import time

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

UUID_FD2D = "0000fd2d-0000-1000-8000-00805f9b34fb"     # Xiaomi/MIUI SPP (geração 5 e antes)
UUID_MIWEAR = "df21fe2c-2515-4fdb-8886-f12c4d67927c"   # "miwear" (6 Pro / 8 / geração nova)
UUIDS = {"miwear": UUID_MIWEAR, "fd2d": UUID_FD2D}
PATH = "/io/github/bora/redmibuds/probe"

HEADER = b"\xfe\xdc\xba"
TAIL = b"\xef"
FLAG_COMMAND = 0x80
FLAG_WANTS = 0x40
FLAG_APP = 0x04

OP_TARGET_INFO = 0x02
OP_GET_CONFIG = 0xF3
OP_AUTH_CHALLENGE = 0x50
OP_AUTH_CONFIRM = 0x51

ATTR_BATTERY = 7
PARTS = ("left", "right", "case")

# ---- SAFER+ (Ar' do Core Spec, bloco E1) — mesma transformação do redmi-bridge/Gadgetbridge


def _safer_tables():
    exp = [0 if i == 128 else pow(45, i, 257) for i in range(256)]
    log = [0] * 256
    for i, value in enumerate(exp):
        log[value] = i
    log[0] = 128
    bias = [[0] * 16 for _ in range(16)]
    for i in range(16):
        for j in range(16):
            value = pow(45, pow(45, 17 * (i + 2) + j + 1, 257), 257)
            bias[i][j] = 0 if value == 256 else value
    return exp, log, bias


SAFER_EXP, SAFER_LOG, SAFER_BIAS = _safer_tables()
SAFER_XOR = [bool(0x9999 >> i & 1) for i in range(16)]
SAFER_PHT = [
    [2, 1, 1, 1, 4, 2, 1, 1, 2, 2, 4, 2, 4, 4, 16, 8],
    [2, 1, 1, 1, 4, 2, 1, 1, 1, 1, 2, 1, 2, 2, 8, 4],
    [1, 1, 4, 2, 2, 2, 4, 2, 16, 8, 4, 4, 2, 1, 1, 1],
    [1, 1, 4, 2, 1, 1, 2, 1, 8, 4, 2, 2, 2, 1, 1, 1],
    [16, 8, 2, 2, 4, 2, 4, 4, 1, 1, 4, 2, 1, 1, 2, 1],
    [8, 4, 1, 1, 2, 1, 2, 2, 1, 1, 4, 2, 1, 1, 2, 1],
    [2, 2, 4, 2, 4, 4, 16, 8, 2, 1, 1, 1, 4, 2, 1, 1],
    [1, 1, 2, 1, 2, 2, 8, 4, 2, 1, 1, 1, 4, 2, 1, 1],
    [4, 2, 4, 4, 16, 8, 2, 2, 1, 1, 2, 1, 1, 1, 4, 2],
    [2, 1, 2, 2, 8, 4, 1, 1, 1, 1, 2, 1, 1, 1, 4, 2],
    [4, 4, 16, 8, 1, 1, 2, 1, 4, 2, 1, 1, 4, 2, 2, 2],
    [2, 2, 8, 4, 1, 1, 2, 1, 4, 2, 1, 1, 2, 1, 1, 1],
    [1, 1, 2, 1, 1, 1, 4, 2, 4, 4, 16, 8, 2, 2, 4, 2],
    [1, 1, 2, 1, 1, 1, 4, 2, 2, 2, 8, 4, 1, 1, 2, 1],
    [4, 2, 1, 1, 2, 1, 1, 1, 4, 2, 2, 2, 16, 8, 4, 4],
    [4, 2, 1, 1, 2, 1, 1, 1, 2, 1, 1, 1, 8, 4, 2, 2],
]
AUTH_BLOCK = bytes([0x11, 0x22, 0x33, 0x33, 0x22, 0x11] * 2 + [0x11, 0x22, 0x33, 0x33])


def _mix(a, b, xor):
    return [(x ^ y) if use_xor else (x + y) & 0xFF
            for x, y, use_xor in zip(a, b, xor)]


def auth_response(challenge):
    key = list(bytes(challenge))
    key[15] ^= 6
    register = key + [0]
    for byte in key:
        register[16] ^= byte
    keys = [key]
    for k in range(1, 17):
        register = [((byte >> 5) | (byte << 3)) & 0xFF for byte in register]
        keys.append([(register[(k + i) % 17] + SAFER_BIAS[k - 1][i]) & 0xFF
                     for i in range(16)])
    plain = list(AUTH_BLOCK)
    block = list(plain)
    inverse = [not use_xor for use_xor in SAFER_XOR]
    for r in range(8):
        if r == 2:
            block = _mix(block, plain, SAFER_XOR)
        block = _mix(block, keys[2 * r], SAFER_XOR)
        block = [SAFER_EXP[b] if use_xor else SAFER_LOG[b]
                 for b, use_xor in zip(block, SAFER_XOR)]
        block = _mix(block, keys[2 * r + 1], inverse)
        block = [sum(c * b for c, b in zip(row, block)) & 0xFF for row in SAFER_PHT]
    return bytes(_mix(block, keys[16], SAFER_XOR))


# ---- framing

def encode(opcode, sn, param=b"", flags=FLAG_COMMAND | FLAG_WANTS):
    body = bytes([sn & 0xFF]) + param
    return HEADER + bytes([flags, opcode]) + struct.pack(">H", len(body)) + body + TAIL


def encode_response(opcode, sn, payload=b""):
    body = b"\x00" + bytes([sn & 0xFF]) + payload
    return HEADER + bytes([FLAG_APP, opcode]) + struct.pack(">H", len(body)) + body + TAIL


def split_frames(buf):
    out = []
    while True:
        i = buf.find(HEADER)
        if i < 0:
            return out, b""
        buf = buf[i:]
        if len(buf) < 7:
            return out, buf
        size = struct.unpack(">H", buf[5:7])[0]
        total = 8 + size
        if len(buf) < total:
            return out, buf
        if buf[total - 1:total] != TAIL:
            buf = buf[1:]
            continue
        out.append(buf[:total])
        buf = buf[total:]


def tlvs(payload):
    attrs, i = {}, 0
    while i < len(payload):
        n = payload[i]
        if n == 0 or i + n > len(payload):
            break
        attrs[payload[i + 1]] = payload[i + 2: i + 1 + n]
        i += 1 + n
    return attrs


def battery(values):
    out, charging = {}, []
    for name, b in zip(PARTS, values):
        if b == 0xFF:
            continue
        lvl = b & 0x7F
        if lvl > 100:
            continue
        out[name] = lvl
        if b & 0x80:
            charging.append(name)
    out["charging"] = charging
    return out


class Session:
    def __init__(self, address, uuid, want_eq, want_anc):
        self.address = address
        self.uuid = uuid
        self.want_eq = want_eq
        self.want_anc = want_anc
        self.sock = None
        self.sn = 0
        self.seen = []
        self.authenticated = False
        self.finished = False

    def sn_next(self):
        self.sn = (self.sn % 0xFE) + 1
        return self.sn

    def send(self, data):
        try:
            self.sock.sendall(data)
            print(f"  TX {data.hex(' ')}")
        except OSError as e:
            print("  send erro:", e)

    def read_for(self, seconds):
        frames = []
        buf = b""
        end = time.time() + seconds
        while time.time() < end:
            self.sock.settimeout(max(0.2, end - time.time()))
            try:
                chunk = self.sock.recv(2048)
            except socket.timeout:
                break
            except OSError as e:
                print("  recv erro:", e)
                break
            if not chunk:
                break
            buf += chunk
            got, buf = split_frames(buf)
            for f in got:
                print(f"  RX {f.hex(' ')}")
                self.seen.append(f)
                frames.append(f)
                self.on_frame(f)
        return frames

    def on_frame(self, f):
        flags = f[3]
        opcode = f[4]
        body = f[7:-1]
        if opcode == OP_AUTH_CHALLENGE:
            payload = body[2:] if flags & FLAG_COMMAND else body[2:]
            challenge = payload[1:17] if len(payload) >= 17 else payload[:16]
            print(f"  -> desafio de {len(challenge)} bytes, respondendo com SAFER+")
            self.send(encode_response(OP_AUTH_CHALLENGE, body[1],
                                      b"\x01" + auth_response(challenge)))
            if flags & FLAG_COMMAND:
                self.send(encode(OP_AUTH_CONFIRM, self.sn_next(), b"\x01\x00",
                                 flags=FLAG_COMMAND | FLAG_WANTS | FLAG_APP))
            self.authenticated = True
        elif opcode == OP_AUTH_CONFIRM and flags & FLAG_COMMAND:
            print("  -> confirmação do fone: autenticado")
            self.send(encode_response(OP_AUTH_CONFIRM, body[1], b"\x01"))

    def run(self):
        self.sock = socket.socket(fileno=self.fd)
        self.sock.settimeout(4)
        print("== escuta passiva 3s ==")
        self.read_for(3)
        if not self.authenticated:
            print("== desafio nosso (C4 50) ==")
            challenge = bytes(range(0x10, 0x20))
            self.send(encode(OP_AUTH_CHALLENGE, self.sn_next(), b"\x01" + challenge,
                             flags=FLAG_COMMAND | FLAG_WANTS | FLAG_APP))
            self.read_for(4)
        print("== GetTargetInfo ==")
        self.send(encode(OP_TARGET_INFO, self.sn_next(), b"\xff\xff\xff\xff"))
        self.read_for(5)
        if self.want_anc:
            for cfg in (11, 0x0B):
                print(f"== GetConfig {cfg:#x} ==")
                self.send(encode(OP_GET_CONFIG, self.sn_next(), struct.pack(">H", cfg)))
                self.read_for(4)
        if self.want_eq:
            print("== GetConfig 0x0007 (EQ) ==")
            self.send(encode(OP_GET_CONFIG, self.sn_next(), struct.pack(">H", 7)))
            self.read_for(4)
        self.report()
        self.sock.close()
        self.finished = True
        return False

    def report(self):
        print("\n== resumo ==")
        if not self.seen:
            print("nada recebido — canal abriu e ficou mudo")
            return
        for f in self.seen:
            flags, opcode = f[3], f[4]
            body = f[7:-1]
            if opcode == OP_TARGET_INFO and flags & FLAG_APP:
                attrs = tlvs(body[2:])
                for t, v in sorted(attrs.items()):
                    print(f"  attr {t:2}: {v.hex(' ')}")
                if ATTR_BATTERY in attrs:
                    print("  BATERIA:", json.dumps(battery(attrs[ATTR_BATTERY])))
            elif opcode == 0xF2:
                print(f"  config: {body[2:].hex(' ')}")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    address = args[0] if args else "54:84:50:0B:78:F8"
    which = "miwear"
    for a in sys.argv[1:]:
        if a.startswith("--uuid="):
            which = a.split("=", 1)[1]
    if "--fd2d" in sys.argv:
        which = "fd2d"
    uuid = UUIDS[which]
    print(f"device {address}  uuid {which} ({uuid})")

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    session = Session(address, uuid, "--eq" in sys.argv, "--anc" in sys.argv)

    class Profile(dbus.service.Object):
        @dbus.service.method("org.bluez.Profile1", in_signature="", out_signature="")
        def Release(self):
            pass

        @dbus.service.method("org.bluez.Profile1", in_signature="oha{sv}", out_signature="")
        def NewConnection(self, path, fd, properties):
            session.fd = fd.take()
            GLib.idle_add(session.run)

        @dbus.service.method("org.bluez.Profile1", in_signature="o", out_signature="")
        def RequestDisconnection(self, path):
            pass

    Profile(bus, PATH)
    manager = dbus.Interface(bus.get_object("org.bluez", "/org/bluez"),
                             "org.bluez.ProfileManager1")
    try:
        manager.RegisterProfile(PATH, uuid, dbus.Dictionary(
            {"Name": "redmi-probe", "Role": "client"}, signature="sv"))
    except dbus.DBusException as e:
        print("RegisterProfile:", e.get_dbus_message())
        return 2

    dev_path = "/org/bluez/hci0/dev_" + address.replace(":", "_").upper()
    dev = dbus.Interface(bus.get_object("org.bluez", dev_path), "org.bluez.Device1")
    loop = GLib.MainLoop()
    GLib.timeout_add_seconds(45, lambda: (print("timeout do mainloop"), loop.quit(), False)[-1])

    def connect():
        try:
            dev.ConnectProfile(uuid)
        except dbus.DBusException as e:
            print("ConnectProfile:", e.get_dbus_message())
            loop.quit()
        return False

    GLib.idle_add(connect)
    loop.run()
    return 0 if session.seen else 3


if __name__ == "__main__":
    sys.exit(main())
