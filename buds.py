#!/usr/bin/env python3
"""Sessão RCSP dos Redmi Buds 6 Pro (Airoha) sobre RFCOMM.

Fluxo provado na unha nesta máquina:
  - canal vendor FD2D = 24 (SDP: 0000fd2d-...); Airoha_APP = 21; BTFASTPAIR = 23
  - o fone exige SAFER+ nas DUAS direções (C0 50 dele, C4 50 nosso) e repete o
    próprio desafio a cada ~2s até ser respondido; sem auth não responde nada
  - atributo 7 do GetTargetInfo = [left, right, case] (bit7 = carregando, FF = sem leitura)

Uso: /usr/bin/python3 buds.py [--eq] [--anc] [--channel 24] [MAC]
"""
import json
import socket
import struct
import sys
import time

from client import (OP_AUTH_CHALLENGE, OP_AUTH_CONFIRM, OP_GET_CONFIG,
                    OP_TARGET_INFO, auth_response, battery, encode,
                    encode_response, tlvs)

OP_SET_TARGET_INFO = 0x08
OP_SET_CONFIG = 0xF2
OP_GET_CONFIG_RESP = 0xF3

MAC_DEFAULT = "54:84:50:0B:78:F8"
CHANNEL_DEFAULT = 24
HEADER = b"\xfe\xdc\xba"
FLAG_COMMAND = 0x80


class Buds:
    def __init__(self, mac, channel):
        self.mac = mac
        self.channel = channel
        self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                                  socket.BTPROTO_RFCOMM)
        self.sock.settimeout(5)
        self.sn = 0
        self.rx = []
        self.buf = b""
        self.answered = set()
        self.authenticated = False
        self.challenge = bytes(range(0x10, 0x20))

    def connect(self, attempts=8, delay=0.4):
        """RFCOMM recém-fechado fica EBUSY por um instante: tenta de novo."""
        last = None
        for _ in range(attempts):
            self.sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM,
                                      socket.BTPROTO_RFCOMM)
            self.sock.settimeout(5)
            try:
                self.sock.connect((self.mac, self.channel))
                return
            except OSError as error:
                last = error
                try:
                    self.sock.close()
                except OSError:
                    pass
                if error.errno != 16:   # só insiste em EBUSY
                    raise
                time.sleep(delay)
        raise last

    def sn_next(self):
        self.sn = (self.sn % 0xFD) + 1
        return self.sn

    def send(self, data):
        self.sock.sendall(data)

    def pump(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.sock.settimeout(max(0.2, end - time.time()))
            try:
                chunk = self.sock.recv(2048)
            except socket.timeout:
                break
            except OSError as e:
                print(f"  [recv erro: {e}]")
                break
            if not chunk:
                break
            self.buf += chunk
            while True:
                i = self.buf.find(HEADER)
                if i < 0:
                    self.buf = b""
                    break
                self.buf = self.buf[i:]
                if len(self.buf) < 7:
                    break
                size = struct.unpack(">H", self.buf[5:7])[0]
                total = 8 + size
                if len(self.buf) < total:
                    break
                if self.buf[total - 1] != 0xEF:
                    self.buf = self.buf[1:]
                    continue
                frame, self.buf = self.buf[:total], self.buf[total:]
                print(f"  RX {frame.hex(' ')}")
                self.rx.append(frame)
                self.handle(frame)

    def handle(self, frame):
        flags, opcode = frame[3], frame[4]
        body = frame[7:-1]
        sn = body[1] if len(body) > 1 else 0
        if opcode == OP_AUTH_CHALLENGE and flags & FLAG_COMMAND:
            challenge = body[2:18]   # frame de comando: <sn> 01 <16 bytes> (sem status)
            key = (opcode, sn, challenge)
            if key in self.answered:
                return
            self.answered.add(key)
            answer = encode_response(OP_AUTH_CHALLENGE, sn,
                                     b"\x01" + auth_response(challenge))
            print(f"  TX resposta ao desafio do fone (sn={sn:#04x})")
            self.send(answer)
            confirm = encode(OP_AUTH_CONFIRM, self.sn_next(), b"\x01\x00", flags=0xC4)
            print("  TX confirmação nossa")
            self.send(confirm)
            self.authenticated = True
        elif opcode == OP_AUTH_CHALLENGE and not flags & FLAG_COMMAND:
            their = body[3:19]
            ours = auth_response(self.challenge)
            print(f"  resposta do fone ao nosso desafio: {'confere' if their == ours else 'NÃO confere'}")
            confirm = encode(OP_AUTH_CONFIRM, self.sn_next(), b"\x01\x00", flags=0xC4)
            print("  TX confirmação nossa")
            self.send(confirm)
        elif opcode == OP_AUTH_CONFIRM and flags & FLAG_COMMAND:
            print("  TX confirmação de volta")
            self.send(encode_response(OP_AUTH_CONFIRM, sn, b"\x01"))
        elif opcode == OP_AUTH_CONFIRM:
            print("  fone confirmou o nosso lado: sessão autenticada")

    def wait_for(self, opcode, seconds, resend=None):
        end = time.time() + seconds
        while time.time() < end:
            before = len(self.rx)
            self.pump(min(1.0, end - time.time()))
            for f in self.rx[before:]:
                if f[4] == opcode:
                    return f
            if resend and time.time() < end - 1:
                self.send(resend())
        return None

    def handshake(self):
        """O fone só fala depois do SAFER+ — e nos dois sentidos."""
        frame = encode(OP_AUTH_CHALLENGE, self.sn_next(), b"\x01" + self.challenge,
                       flags=0xC4)
        self.send(frame)
        self.pump(1.5)
        return self.authenticated

    def target_info(self, seconds=20):
        frame = self.wait_for(OP_TARGET_INFO, seconds,
                              lambda: encode(OP_TARGET_INFO, self.sn_next(),
                                             b"\xff\xff\xff\xff"))
        if not frame:
            return None
        body = frame[7:-1]
        return tlvs(body[2:])

    def config(self, cfg_id, seconds=6):
        """GET responde com opcode 0xF3 e payload <len><id u16><valores>."""
        frame = self.wait_for(OP_GET_CONFIG_RESP, seconds,
                              lambda: encode(OP_GET_CONFIG, self.sn_next(),
                                             struct.pack(">H", cfg_id)))
        if not frame:
            return None
        payload = frame[7:-1][2:]
        if len(payload) < 3 or struct.unpack(">H", payload[1:3])[0] != cfg_id:
            return None
        return payload[3:]

    def configs(self, ids, seconds=4):
        """Read several config ids in a single round trip.

        One GET carrying every id costs one exchange instead of one per id, which
        is what keeps a polling session short enough not to fight the next one.
        """
        param = b"".join(struct.pack(">H", cfg) for cfg in ids)
        self.send(encode(OP_GET_CONFIG, self.sn_next(), param))
        out = {}
        end = time.time() + seconds
        while time.time() < end and len(out) < len(ids):
            self.pump(min(1.0, end - time.time()))
            for frame in self.rx:
                if frame[4] != OP_GET_CONFIG_RESP:
                    continue
                payload = frame[7:-1][2:]
                if len(payload) >= 3:
                    cfg = struct.unpack(">H", payload[1:3])[0]
                    out[cfg] = payload[3:]
        return out

    def set_noise(self, mode, seconds=6):
        """ANC é SET_TARGET_INFO (0x08) atributo 4: 02 04 <mode>.
        Escrever só a config 0x0B não move o DSP (comprovado no 6 Lite)."""
        frame = self.wait_for(OP_SET_TARGET_INFO, seconds,
                              lambda: encode(OP_SET_TARGET_INFO, self.sn_next(),
                                             b"\x02\x04" + bytes([mode])))
        return None if frame is None else frame[7]

    def set_config(self, cfg_id, value, seconds=6):
        """SET é opcode 0xF2; responde o mesmo 0xF2 com status 0."""
        param = bytes([len(value) + 2]) + struct.pack(">H", cfg_id) + value
        frame = self.wait_for(OP_SET_CONFIG, seconds,
                              lambda: encode(OP_SET_CONFIG, self.sn_next(), param))
        if not frame:
            return None
        return frame[7]  # status

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
        time.sleep(0.3)   # deixa o DLCI fechar antes da próxima sessão


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    mac = args[0] if args else MAC_DEFAULT
    channel = CHANNEL_DEFAULT
    for i, a in enumerate(sys.argv):
        if a == "--channel" and i + 1 < len(sys.argv):
            channel = int(sys.argv[i + 1])
    b = Buds(mac, channel)
    try:
        b.connect()
    except OSError as e:
        print(f"canal {channel}: {e}")
        return 1
    print(f"canal {channel} aberto")
    try:
        b.handshake()
        attrs = b.target_info()
        if not attrs:
            print("sem resposta a GetTargetInfo")
            return 3
        for t, v in sorted(attrs.items()):
            print(f"  attr {t:2}: {v.hex(' ')}")
        if 7 in attrs:
            print("BATERIA:", json.dumps(battery(attrs[7])))
        if "--eq" in sys.argv:
            print("EQ:", (b.config(0x0007) or b"").hex(" "))
        if "--anc" in sys.argv:
            print("noise 0x0B:", (b.config(0x000B) or b"").hex(" "))
            print("noise 0x11:", (b.config(0x11) or b"").hex(" "))
    finally:
        b.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
