"""The Janitza Modbus address list (UMG 800, firmware 1.7 and later) and the fixed core addresses.

- load_map():     read the Janitza CSV (address,browsePath,length,type,...) -> list of entries
- load_core():    read core_signals.csv (the addresses 1000-1124 we measured and checked ourselves)
- select():       pick entries by browse path, wildcards * and ? allowed
- make_blocks():  join nearby registers into few read requests
- decode():       registers -> number or text
- short_name():   browse path -> short name used in the data (u_l1n_v, p_l1_w, ...)

The CSV logic follows the other team's modbus_map.py, so both read the same file the same way.
Plain Python, no packages.
"""
import csv
import fnmatch
import math
import re
import struct

TYPES = {                       # type in the CSV -> (struct code, bytes per value)
    "string": ("s", 2),
    "float": ("f", 4), "double": ("d", 8),
    "short": ("h", 2), "int16": ("h", 2), "uint16": ("H", 2),
    "integer": ("i", 4), "int32": ("i", 4), "uint32": ("I", 4),
    "long": ("q", 8), "int64": ("q", 8), "uint64": ("Q", 8),
}
MAX_REGS_PER_READ = 120         # Modbus allows 125 registers per request
MAX_GAP = 8                     # small gaps are read along, that saves requests


def load_map(path):
    """Janitza address list -> entries. Arrays (length > 1) become name[0], name[1], ...
    A browse path that appears twice is taken only the first time."""
    entries, seen = [], set()
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if not row or not row[0].strip() or row[0].strip().startswith("#"):
                continue
            if row[0].strip().lower() in ("version", "address"):
                continue
            if len(row) < 4 or not row[1].strip():
                continue                                  # no browse path = not active
            try:
                addr, length = int(row[0]), int(row[2] or 1)
            except ValueError:
                continue
            typ = row[3].strip().lower()
            if typ not in TYPES:
                continue                                  # boolean, uint8 ... not needed
            fmt, size = TYPES[typ]
            base = row[1].split("#")[0].strip()
            if typ == "string":
                items = [(base, addr, length)]
            else:
                rpv = size // 2
                if length > 1 and base.endswith(("[]", "[0]")):
                    base = base[: base.rindex("[")]
                items = [("%s[%d]" % (base, i) if length > 1 else base, addr + i * rpv, rpv) for i in range(length)]
            for name, a, regs in items:
                if name in seen:
                    continue
                seen.add(name)
                entries.append({"path": name, "addr": a, "fmt": fmt, "regs": regs, "type": typ})
    return entries


def load_core(path):
    """core_signals.csv -> entries (all float, 2 registers)."""
    with open(path, encoding="utf-8", newline="") as f:
        lines = [ln for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    out = []
    for r in csv.DictReader(lines):
        out.append({"path": "core/%s" % r["address"].strip(), "addr": int(r["address"]), "fmt": "f", "regs": 2,
                    "type": "float", "name": r["name"].strip(), "unit": r["unit"].strip(), "note": r.get("note", "").strip()})
    return out


def select(entries, patterns):
    chosen = [e for e in entries if any(fnmatch.fnmatchcase(e["path"], p) for p in patterns)]
    return sorted(chosen, key=lambda e: e["addr"])


def make_blocks(entries):
    blocks = []
    for e in sorted(entries, key=lambda e: e["addr"]):
        end = e["addr"] + e["regs"]
        if blocks:
            start, count, members = blocks[-1]
            gap = e["addr"] - (start + count)
            if 0 <= gap <= MAX_GAP and end - start <= MAX_REGS_PER_READ:
                blocks[-1] = (start, max(count, end - start), members + [e])
                continue
        blocks.append((e["addr"], e["regs"], [e]))
    return blocks


def decode(regs, fmt):
    """Janitza: high word first (big endian)."""
    if fmt == "s":
        raw = struct.pack(">%dH" % len(regs), *regs)
        return raw.replace(b"\x00", b"").decode("latin-1").strip()
    v = struct.unpack(">" + fmt, struct.pack(">%dH" % len(regs), *regs))[0]
    return float(v)


# ---------------------------------------------------------------------------------------------
# Short names. The same rules as cpm/snapshot_import.py, so old and new data use the same names.
# ---------------------------------------------------------------------------------------------
PHASE = {"1": "l1", "2": "l2", "3": "l3", "4": "n"}
LL = {"1": "l1l2", "2": "l2l3", "3": "l3l1"}
RULES = [
    (r"Measurements/UG/Freq$", "f_hz", "Hz"),
    (r"Measurements/UG/SymUnbalance$", "u_unbalance_pct", "%"),
    (r"Measurements/UG/U(\d)/ULNRms$", "u_{p}n_v", "V"),
    (r"Measurements/UG/U(\d)/ULNRms/Maximum$", "u_{p}n_v_memmax", "V"),
    (r"Measurements/UG/U(\d)/ULNRms/Minimum$", "u_{p}n_v_memmin", "V"),
    (r"Measurements/UG/U(\d)/ULLRms$", "u_{ll}_v", "V"),
    (r"Measurements/UG/U(\d)/ULNThd$", "thd_u_{p}_pct", "%"),
    (r"VirtualMeter/Group\d+/Energies/Base/WP$", "energy_wh", "Wh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WP_Cons$", "energy_import_wh", "Wh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WP_Supp$", "energy_export_wh", "Wh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WS$", "energy_apparent_vah", "VAh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WQ$", "energy_reactive_varh", "varh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WQ_ConsInd$", "energy_reactive_ind_varh", "varh"),
    (r"VirtualMeter/Group\d+/Energies/Base/WQ_ConsCap$", "energy_reactive_cap_varh", "varh"),
    (r"VirtualMeter/Group\d+/I(\d)/D$", "d_{p}_var", "var"),
    (r"VirtualMeter/Group\d+/I(\d)/IRms$", "i_{p}_a", "A"),
    (r"VirtualMeter/Group\d+/I(\d)/IRms/Maximum$", "i_{p}_a_memmax", "A"),
    (r"VirtualMeter/Group\d+/I(\d)/IThd$", "thd_i_{p}_pct", "%"),
    (r"VirtualMeter/Group\d+/I(\d)/ITdd$", "tdd_i_{p}_pct", "%"),
    (r"VirtualMeter/Group\d+/I(\d)/ICrest$", "crest_i_{p}", "-"),
    (r"VirtualMeter/Group\d+/I(\d)/P$", "p_{p}_w", "W"),
    (r"VirtualMeter/Group\d+/I(\d)/PF1$", "pf1_{p}", "-"),
    (r"VirtualMeter/Group\d+/P$", "p_total_w", "W"),
    (r"VirtualMeter/Group\d+/Q1$", "q1_total_var", "var"),
    (r"VirtualMeter/Group\d+/S$", "s_total_va", "VA"),
    (r"VirtualMeter/Group\d+/D$", "d_total_var", "var"),
    (r"VirtualMeter/Group\d+/PF$", "pf_total", "-"),
    (r"VirtualMeter/Group\d+/SymUnbalance$", "i_unbalance_pct", "%"),
]


def short_name(path):
    """Browse path -> (short name, unit). Unknown paths get a readable name made from the path."""
    s = path.replace("Device/", "")
    # Harmonics (checked 28 Nov 2026 against the meters' own THD values):
    #   ULNHarmonics[k] = voltage of harmonic order k+1 in V (k = 0 is the 50 Hz fundamental)
    #   IHarmonics[k]   = current of the ODD order 2k+1 in A (1, 3, 5, ... 25)
    m = re.search(r"Measurements/UG/U(\d)/ULNHarmonics\[(\d+)\]$", s)
    if m:
        return "u_%sn_h%02d_v" % (PHASE[m.group(1)], int(m.group(2)) + 1), "V"
    m = re.search(r"VirtualMeter/Group\d+/I(\d)/IHarmonics\[(\d+)\]$", s)
    if m:
        return "i_%s_h%02d_a" % (PHASE[m.group(1)], 2 * int(m.group(2)) + 1), "A"
    for rx, pattern, unit in RULES:
        m = re.search(rx, s)
        if m:
            g = m.groups()
            p = g[0] if g else ""
            return pattern.format(p=PHASE.get(p, p), ll=LL.get(p, p), k=g[1] if len(g) > 1 else ""), unit
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_"), ""


def is_number(v):
    return isinstance(v, float) and not math.isnan(v) and not math.isinf(v)


OLD_HARMONIC = re.compile(r"^h_([ui])_(l1|l2|l3|n)_(\d+)(_avg|_min|_max|_n)?$")


def canonical(name):
    """Names written by versions 1.0.0-1.0.2 (h_u_l1_4, h_i_l1_1) -> the names used since 1.0.3."""
    m = OLD_HARMONIC.match(name)
    if not m:
        return name
    kind, ph, k, suffix = m.group(1), m.group(2), int(m.group(3)), m.group(4) or ""
    if kind == "u":
        return "u_%sn_h%02d_v%s" % (ph, k + 1, suffix)
    return "i_%s_h%02d_a%s" % (ph, 2 * k + 1, suffix)
