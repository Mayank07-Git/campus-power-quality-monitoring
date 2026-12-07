"""A tiny fake UMG 800 for the tests: Modbus TCP, answers function code 3 only, remembers every
function code it was sent. Registers that are not defined answer with exception 2, like the real meter.
Also writes a small Janitza-style address list (made-up addresses, for tests only)."""
import socket
import struct
import threading

CORE = {1000: 230.1, 1002: 231.2, 1004: 229.3, 1006: 399.0, 1008: 400.1, 1010: 398.7, 1012: 20.3, 1014: 14.0,
        1016: 16.3, 1018: 8.8, 1020: 8.6, 1022: 50.6, 1024: 4537.0, 1026: 3157.0, 1028: 3666.0, 1030: 11360.0,
        1032: 4643.0, 1034: 3226.0, 1036: 3733.0, 1038: 11602.0, 1040: -812.0, 1042: 455.0, 1044: 640.0,
        1046: 283.0, 1048: 0.977, 1050: 0.978, 1052: 0.982, 1054: 50.01, 1114: 2.1, 1116: 2.3, 1118: 2.2,
        1120: 9.2, 1122: 17.0, 1124: 11.8}
# made-up list: (address, browsePath, length, type, value(s))
MAP = [
    (19000, "Device/Measurements/UG/U1/ULNRms", 1, "float", 230.1),
    (19002, "Device/Measurements/UG/U2/ULNRms", 1, "float", 231.2),
    (19004, "Device/Measurements/UG/U3/ULNRms", 1, "float", 229.3),
    (19010, "Device/Measurements/UG/Freq", 1, "float", 50.01),
    (19020, "Device/VirtualMeter/Group1/I1/IRms", 1, "float", 20.3),
    (19022, "Device/VirtualMeter/Group1/I2/IRms", 1, "float", 14.0),
    (19024, "Device/VirtualMeter/Group1/I3/IRms", 1, "float", 16.3),
    (19026, "Device/VirtualMeter/Group1/I4/IRms", 1, "float", 3.3),
    (19030, "Device/VirtualMeter/Group1/I1/P", 1, "float", 4537.0),
    (19032, "Device/VirtualMeter/Group1/I2/P", 1, "float", 3157.0),
    (19034, "Device/VirtualMeter/Group1/I3/P", 1, "float", 3666.0),
    (19040, "Device/VirtualMeter/Group1/P", 1, "float", 11360.0),
    (19042, "Device/VirtualMeter/Group1/Q1", 1, "float", 250.0),
    (19044, "Device/VirtualMeter/Group1/S", 1, "float", 11602.0),
    (19046, "Device/VirtualMeter/Group1/PF", 1, "float", 0.979),
    (19100, "Device/Measurements/UG/U1/ULNThd", 1, "float", 2.1),
    (19102, "Device/Measurements/UG/U2/ULNThd", 1, "float", 2.3),
    (19104, "Device/Measurements/UG/U3/ULNThd", 1, "float", 2.2),
    (19106, "Device/Measurements/UG/SymUnbalance", 1, "float", 0.3),
    (19110, "Device/VirtualMeter/Group1/I1/ITdd", 1, "float", 4.4),
    (19112, "Device/VirtualMeter/Group1/I1/D", 1, "float", 0.0),        # NOT served: meter refuses it
    (19120, "Device/VirtualMeter/Group1/Energies/Base/WP", 1, "double", 123456789.5),
    (19500, "Device/VirtualMeter/Group1/I1/IHarmonics", 40, "float", [20.0 / (k + 1) for k in range(40)]),
    (19700, "Device/Measurements/UG/U1/ULNHarmonics", 20, "float", [230.0] + [1.0 / (k + 1) for k in range(1, 20)]),
    (19900, "Device/Info/Name", 8, "string", "UMG 3.105"),
    (19920, "Device/VirtualMeter/Group1/Name", 8, "string", "Einspeisung"),
    (19930, "Device/VirtualMeter/Group2/Name", 8, "string", "Sondermessung PE"),
    (19960, "Device/VirtualMeter/Group2/I1/IRms", 1, "float", 0.042),   # PE current (made up)
    (19950, "Device/Info/SerialNumber", 1, "uint64", 7),                 # not selected
]
REFUSED = {19112}


def registers():
    regs = {}
    for a, v in CORE.items():
        regs.update(zip((a, a + 1), struct.unpack(">HH", struct.pack(">f", v))))
    for a, _p, length, typ, v in MAP:
        if a in REFUSED:
            continue
        if typ == "float":
            vals = v if isinstance(v, list) else [v]
            for i, x in enumerate(vals):
                regs.update(zip((a + 2 * i, a + 2 * i + 1), struct.unpack(">HH", struct.pack(">f", x))))
        elif typ == "double":
            regs.update(zip(range(a, a + 4), struct.unpack(">4H", struct.pack(">d", v))))
        elif typ == "uint64":
            regs.update(zip(range(a, a + 4), struct.unpack(">4H", struct.pack(">Q", v))))
        elif typ == "string":
            raw = v.encode().ljust(2 * length, b"\0")
            regs.update(zip(range(a, a + length), struct.unpack(">%dH" % length, raw)))
    return regs


def write_map(path):
    with open(path, "w", encoding="utf-8") as f:
        f.write("version,1,fileVersion,1\naddress,browsePath,length,type,scale,readOnly,comment\n")
        f.write("# test list, made-up addresses\n")
        for a, p, length, typ, _v in MAP:
            f.write("%d,%s,%d,%s,,1,\n" % (a, p, length, typ))


class FakeMeter:
    def __init__(self):
        self.regs = registers()
        self.codes = set()
        self.requests = 0
        self.slow_from = None          # addresses >= this answer only after 2.5 s (like real harmonics)
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self.running:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            while True:
                head = conn.recv(7)
                if len(head) < 7:
                    return
                tid, _pid, length, uid = struct.unpack(">HHHB", head)
                body = conn.recv(length - 1)
                fc = body[0]
                self.codes.add(fc)
                self.requests += 1
                if fc != 3:
                    out = struct.pack(">BB", fc | 0x80, 1)
                else:
                    addr, count = struct.unpack(">HH", body[1:5])
                    if self.slow_from is not None and self.slow_from <= addr < 19900:
                        import time
                        time.sleep(2.5)
                    want = range(addr, addr + count)
                    if all(a in self.regs for a in want):
                        out = struct.pack(">BB", 3, 2 * count) + struct.pack(">%dH" % count, *[self.regs[a] for a in want])
                    else:
                        out = struct.pack(">BB", 0x83, 2)
                conn.sendall(struct.pack(">HHHB", tid, 0, len(out) + 1, uid) + out)
        except OSError:
            return
        finally:
            conn.close()

    def stop(self):
        self.running = False
        self.sock.close()
