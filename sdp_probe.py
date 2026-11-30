#!/usr/bin/env python3
"""Cliente SDP mínimo (L2CAP PSM 1) — lista serviços do fone com canal RFCOMM/PSM.

Sem root e sem sdptool. Usa o browse group 0x1002 (padrão UUID16, que este
servidor SDP aceita; padrão 128-bit devolve SDP_INVALID_SYNTAX).
"""
import socket
import struct
import sys

MAC_DEFAULT = "54:84:50:0B:78:F8"
BROWSE_GROUP = 0x1002


def de(tag, payload):
    return bytes([tag, len(payload)]) + payload


# tamanho do campo "length" no header do data element, por tipo
DE_SIZE = {0x00: 0, 0x08: 1, 0x09: 2, 0x0A: 4, 0x0B: 8, 0x19: 2, 0x1A: 4,
           0x1B: 16, 0x1C: 16, 0x25: 1, 0x26: 2, 0x28: 1, 0x29: 1,
           0x35: 1, 0x36: 2, 0x37: 4, 0x38: 1}


def parse_de(data, i=0):
    """(tag, value, next_index). O tamanho vem dos 3 bits baixos do header.
    Só container (0x35/0x36/0x37) e string (0x25/0x26) têm prefixo de tamanho;
    nos tipos numéricos o próprio header já é o tamanho fixo."""
    tag = data[i]
    size = DE_SIZE.get(tag)
    if size is None:
        raise ValueError(f"data element 0x{tag:02x} não suportado em {i}")
    kind = tag & 0xF8
    prefixed = kind in (0x30, 0x38) or tag in (0x25, 0x26)
    if prefixed:
        n = int.from_bytes(data[i + 1:i + 1 + size], "big") if size else 0
        start = i + 1 + size
    else:
        n = size
        start = i + 1
    body = data[start:start + n]
    if kind in (0x30, 0x38):          # sequence / alternative
        items, j = [], 0
        while j < len(body):
            _, v, j = parse_de(body, j)
            items.append(v)
        return tag, items, start + n
    if tag in (0x08, 0x09, 0x0A, 0x0B, 0x19, 0x1A):
        return tag, int.from_bytes(body, "big"), start + n
    if tag in (0x1B, 0x1C):
        return tag, bytes(body).hex(), start + n
    if tag in (0x25, 0x26):
        return tag, body.decode("utf-8", "replace"), start + n
    if tag in (0x28, 0x29):
        return tag, bool(body[0]), start + n
    return tag, body, start + n


def ask(mac, pattern, attr_range=b"\x35\x05\x0a\x00\x00\xff\xff"):
    s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
    s.settimeout(10)
    s.connect((mac, 1))
    params = pattern + struct.pack(">H", 0xFFFF) + attr_range + b"\x00"
    s.sendall(bytes([0x06]) + struct.pack(">HH", 1, len(params)) + params)
    data = b""
    try:
        while True:
            chunk = s.recv(8192)
            if not chunk:
                break
            data += chunk
            if len(data) >= 5 and len(data) >= 5 + struct.unpack(">H", data[3:5])[0]:
                break
    except socket.timeout:
        pass
    s.close()
    return data


def records(mac):
    data = ask(mac, bytes([0x35, 0x03, 0x19, BROWSE_GROUP >> 8, BROWSE_GROUP & 0xFF]))
    if not data or data[0] != 0x07:
        raise SystemExit(f"resposta inesperada: {data.hex(' ') if data else 'vazia'}")
    params = data[5:]
    _, recs, _ = parse_de(params[2:])
    return [r for r in recs if isinstance(r, list)]


def describe(rec):
    out = {"name": None, "classes": [], "channels": [], "psm": []}
    for k in range(0, len(rec) - 1, 2):
        attr, value = rec[k], rec[k + 1]
        if attr == 0x0100 and isinstance(value, str):
            out["name"] = value
        elif attr == 0x0001 and isinstance(value, list):
            out["classes"] = [hex(v) if isinstance(v, int) else v for v in value]
        elif attr == 0x0004 and isinstance(value, list):
            for desc in value:
                if not isinstance(desc, list) or not desc:
                    continue
                proto_uuid, params = desc[0], desc[1:]
                if proto_uuid == 0x0003 and params:      # RFCOMM -> canal
                    out["channels"].append(params[-1])
                elif proto_uuid == 0x0100 and params:    # L2CAP -> PSM
                    out["psm"].append(params[-1])
    return out


def main():
    mac = sys.argv[1] if len(sys.argv) > 1 else MAC_DEFAULT
    recs = records(mac)
    print(f"{len(recs)} service records em {mac}\n")
    for rec in recs:
        d = describe(rec)
        tag = ""
        if d["channels"]:
            tag = f"RFCOMM canal {d['channels']}"
        elif d["psm"]:
            tag = f"L2CAP PSM {[hex(p) for p in d['psm']]}"
        print(f"  nome={d['name']!r:28} classes={d['classes']}  {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
