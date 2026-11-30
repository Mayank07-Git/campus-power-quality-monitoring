"""The smallest possible Modbus TCP client, and it can only READ.

It sends function code 3 (read holding registers) and nothing else. There is no code
in this file that could write to a meter or change a setting.
It needs only Python itself, no extra packages.
"""
import csv
import socket
import struct

FUNCTION_READ_HOLDING = 3          # the only function code this file ever sends
MAX_COUNT = 120                    # Modbus allows 125 registers per request; we stay below

EXCEPTIONS = {
    1: "illegal function",
    2: "illegal data address (this register does not exist on the meter)",
    3: "illegal data value",
    4: "device failure",
    6: "device busy",
    10: "gateway path unavailable",
    11: "gateway target did not respond",
}


class ModbusError(Exception):
    """The meter answered, but with a Modbus exception code."""

    def __init__(self, code):
        self.code = code
        Exception.__init__(self, "Modbus exception %d: %s" % (code, EXCEPTIONS.get(code, "unknown")))


class ReadOnlyClient:
    def __init__(self, host, port=502, unit_id=1, timeout=2.0):
        self.host, self.port, self.unit_id, self.timeout = host, int(port), int(unit_id), timeout
        self.sock = None
        self.tid = 0

    def connect(self):
        self.close()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def _recv(self, n):
        data = b""
        while len(data) < n:
            part = self.sock.recv(n - len(data))
            if not part:
                raise ConnectionError("the meter closed the connection")
            data += part
        return data

    def read(self, address, count):
        """Read `count` 16-bit registers starting at `address`. Returns a list of ints."""
        if not 1 <= count <= MAX_COUNT:
            raise ValueError("count must be 1..%d" % MAX_COUNT)
        if not 0 <= address <= 65535 or address + count > 65536:
            raise ValueError("address out of range")
        if self.sock is None:
            self.connect()
        self.tid = (self.tid + 1) & 0xFFFF
        request = struct.pack(">HHHBBHH", self.tid, 0, 6, self.unit_id, FUNCTION_READ_HOLDING, address, count)
        self.sock.sendall(request)
        tid, pid, length, _uid = struct.unpack(">HHHB", self._recv(7))
        if pid != 0 or not 2 <= length <= 254:
            raise ConnectionError("the answer is not Modbus")
        body = self._recv(length - 1)
        if tid != self.tid:
            raise ConnectionError("the answer does not belong to our request")
        if body[0] == FUNCTION_READ_HOLDING | 0x80:
            raise ModbusError(body[1])
        if body[0] != FUNCTION_READ_HOLDING or body[1] != 2 * count or len(body) != 2 + 2 * count:
            raise ConnectionError("unexpected answer from the meter")
        return list(struct.unpack(">%dH" % count, body[2:]))


def float_be(hi, lo):
    """Two registers -> float, high word first (Janitza standard)."""
    return struct.unpack(">f", struct.pack(">HH", hi, lo))[0]


# The five meters released by facility management (lab e-mail, 13 Nov 2026). Any other address is
# refused, so a typing error can never make us talk to a device we were not given.
RELEASED = {"139.6.51.92", "139.6.51.142", "139.6.51.143", "139.6.51.144", "139.6.51.140"}
LOCAL = {"127.0.0.1", "localhost"}          # the simulator on your own laptop


def load_meters(path, only=None):
    """Read meters.csv (same file format as the main project). Lines starting with # are comments."""
    with open(path, newline="", encoding="utf-8") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    meters = []
    for r in csv.DictReader(lines):
        if r["enabled"].strip() not in ("1", "true", "yes") or not r["host"].strip():
            continue
        if only and r["id"].strip() not in only:
            continue
        if r["host"].strip() not in RELEASED | LOCAL:
            raise ValueError("%s: %s is not one of the five released meters. Not allowed." % (r["id"].strip(), r["host"].strip()))
        meters.append({
            "id": r["id"].strip(),
            "name": r["name"].strip(),
            "host": r["host"].strip(),
            "port": int(r["port"]),
            "unit_id": int(r["unit_id"]),
            "poll_s": float(r["poll_s"]),
        })
    return meters
