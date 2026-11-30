"""Public NILM data for the devices we cannot measure: PLAID (plug loads, incl. heaters) and BLOND
(office devices in a German building). Runs on your laptop. Never talks to the lab PC or the meters.

Why: our own recordings have no heaters and few office devices. These two data sets fill the gaps.
They are only used to LEARN from. Every test result in the report comes from our own recordings.

  PLAID: 17 appliance types, short 30 kHz recordings of single devices, US homes (120 V, 60 Hz)
    python nilm/public_data.py plaid-download        metadata + submetered.zip -> data/public/plaid/
    python nilm/public_data.py plaid                 one row of features per recording -> data/public/plaid_features.csv

  BLOND: office floor in Germany (230 V, 50 Hz), we use only the ready-made 1-second summary files
    python nilm/public_data.py blond-download --days 2017-03-20:2017-03-26
    python nilm/public_data.py blond                 -> data/public/blond_1s/ and data/public/blond_appliances.csv

  If something fails
    python nilm/public_data.py inspect <file or folder>      prints what is inside; send the output

Formats were taken from the official code of both data sets (PLAID: github.com/jingkungao/PLAID,
BLOND: github.com/kriechi/building-level-office-environment-dataset). The downloads could not be
tested from the workspace where this was written (figshare and mediaTUM were not reachable there).
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

TZ = "Europe/Berlin"
PLAID_ARTICLE = 10084619                   # PLAID 2018 on figshare (doi 10.6084/m9.figshare.10084619)
PLAID_FILES = ("metadata_submetered.json", "submetered.zip")
FIGSHARE_API = "https://api.figshare.com/v2/articles/{}"
BLOND_PAGE = "https://mediatum.ub.tum.de/1375836"
# The usual mediaTUM pattern (user and password = dataset number). NOT verified: check the page above.
BLOND_RSYNC = "rsync://m1375836@dataserv.ub.tum.de/m1375836/"
BLOND_PASSWORD = "m1375836"
BLOND_50 = (dt.date(2016, 10, 1), dt.date(2017, 4, 30))
ON_W = 2.0                                 # a socket counts as "on" above this real power
EMPTY = "(none)"                           # socket empty, or no appliance booked yet


# ---------------------------------------------------------------- load types

def load_type_rules(path: str | Path = Path(__file__).with_name("load_types.csv")) -> list[tuple[re.Pattern, str]]:
    lines = [ln for ln in Path(path).read_text(encoding="utf-8").splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    rules = []
    for ln in lines[1:]:                                   # first line is the header
        pattern, load_type = [c.strip() for c in ln.rsplit(",", 1)]
        rules.append((re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE), load_type))
    return rules


def load_type(name, rules) -> str:
    text = " ".join(str(n) for n in (name if isinstance(name, (list, tuple)) else [name]) if n)
    for rx, lt in rules:
        if rx.search(text):
            return lt
    return "other"


# ---------------------------------------------------------------- waveform features (PLAID)

def waveform_features(i, v, fs: float) -> dict:
    """Features of one recording of current i [A] and voltage v [V] sampled at fs [Hz].

    Steady state = the last 20 whole mains cycles. The values match what a power meter gives:
    RMS values, real power P, fundamental reactive power Q (+ = current lags), power factor,
    current harmonics in % of the fundamental, and how strong the start-up peak is.
    """
    i = np.asarray(i, dtype=float)
    v = np.asarray(v, dtype=float)
    out = {"duration_s": len(i) / fs}
    vz = v - v.mean()
    if len(vz) > 64:                                        # smooth over about 1 ms so noise makes no extra crossings
        w = max(3, int(fs / 1000) | 1)
        vz = np.convolve(vz, np.ones(w) / w, mode="same")
    k = np.flatnonzero((vz[:-1] < 0) & (vz[1:] >= 0))      # rising zero crossings of the voltage
    if len(k) < 4:
        out["steady_ok"] = False
        return out
    cross = k - vz[k] / (vz[k + 1] - vz[k])                 # sub-sample position of each crossing
    period = float(np.median(np.diff(cross)))
    out["mains_hz"] = fs / period

    cycles = int(min(20, len(cross) - 1))
    s, e = int(round(cross[-1 - cycles])), int(round(cross[-1]))
    iw, vw = i[s:e], v[s:e]
    iw = iw - iw.mean()                                     # remove sensor offset
    vw = vw - vw.mean()
    n = len(iw)
    v_rms, i_rms = float(np.sqrt(np.mean(vw ** 2))), float(np.sqrt(np.mean(iw ** 2)))
    p = float(np.mean(vw * iw))
    xi, xv = np.fft.rfft(iw), np.fft.rfft(vw)
    i1 = abs(xi[cycles]) * np.sqrt(2) / n
    v1 = abs(xv[cycles]) * np.sqrt(2) / n
    phi = np.angle(xv[cycles]) - np.angle(xi[cycles])
    harm = {}
    for h in range(2, 26):
        b = h * cycles
        harm[h] = abs(xi[b]) * np.sqrt(2) / n if b < len(xi) else 0.0
    out.update({
        "v_rms": v_rms, "i_rms": i_rms, "p_w": p, "q_var": float(v1 * i1 * np.sin(phi)),
        "s_va": v_rms * i_rms, "pf": p / (v_rms * i_rms) if v_rms * i_rms > 0 else np.nan,
        "thd_i_pct": 100 * np.sqrt(sum(a ** 2 for a in harm.values())) / i1 if i1 > 0 else np.nan,
        "h3_pct": 100 * harm[3] / i1 if i1 > 0 else np.nan,
        "h5_pct": 100 * harm[5] / i1 if i1 > 0 else np.nan,
        "h7_pct": 100 * harm[7] / i1 if i1 > 0 else np.nan,
    })

    # start-up: RMS current of every cycle, compared with the steady state
    edges = np.round(cross).astype(int)
    c_rms = np.array([np.sqrt(np.mean((i[a:b] - i[a:b].mean()) ** 2)) for a, b in zip(edges[:-1], edges[1:])])
    first_s = max(1, int(round(1.0 / (period / fs))))       # cycles in the first second
    out["steady_ok"] = bool(i_rms > 0.02)                   # device still on at the end of the recording
    if out["steady_ok"]:
        out["inrush_ratio"] = float(c_rms[:first_s].max() / i_rms)
        outside = np.flatnonzero(np.abs(c_rms / i_rms - 1) > 0.1)
        out["settle_s"] = float(edges[outside[-1] + 1] / fs) if len(outside) else 0.0
    return out


def _is_number_row(line: str) -> bool:
    try:
        [float(x) for x in line.strip().split(",")[:2]]
        return True
    except ValueError:
        return False


def read_two_columns(raw: bytes) -> tuple[np.ndarray, np.ndarray]:
    """PLAID csv: column 1 current [A], column 2 voltage [V]; with or without a header line."""
    first = raw[:256].decode("utf-8", "replace").splitlines()[0] if raw else ""
    df = pd.read_csv(io.BytesIO(raw), header=None if _is_number_row(first) else 0, usecols=[0, 1])
    a = df.to_numpy(dtype=float)
    return a[:, 0], a[:, 1]


def read_plaid_meta(path: str | Path) -> dict[str, dict]:
    """Both PLAID layouts: a list of {"id": "1", "meta": {...}} (2014/2017) or {"1": {...}} (2018)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    if isinstance(raw, list):
        for item in raw:
            out[str(item.get("id"))] = item.get("meta", item)
    elif isinstance(raw, dict):
        for k, val in raw.items():
            out[str(k)] = val
    return out


def find_value(obj, keys: tuple[str, ...]):
    """First value for one of keys, searching level by level (top level first)."""
    level = [obj]
    want = {k.lower() for k in keys}
    while level:
        nxt = []
        for d in level:
            if isinstance(d, dict):
                for k, val in d.items():
                    if k.lower() in want and isinstance(val, (str, int, float)) and str(val).strip():
                        return val
                nxt += [val for val in d.values() if isinstance(val, (dict, list))]
            elif isinstance(d, list):
                nxt += [val for val in d if isinstance(val, (dict, list))]
        level = nxt
    return None


def _meta_for(member: str, meta: dict[str, dict]):
    base = Path(member).name
    for key in (Path(base).stem, base, member):
        if key in meta:
            return meta[key]
    return None


def plaid_features(meta_path, zip_path, out_csv, rules, types: set[str] | None = None) -> pd.DataFrame:
    meta = read_plaid_meta(meta_path)
    rows, skipped = [], defaultdict(int)
    with zipfile.ZipFile(zip_path) as zf:
        members = sorted((m for m in zf.namelist() if m.lower().endswith(".csv")),
                         key=lambda m: (len(Path(m).stem), Path(m).stem))
        print(f"{len(members)} recordings in {Path(zip_path).name}, metadata for {len(meta)}")
        for no, member in enumerate(members, start=1):
            m = _meta_for(member, meta)
            if m is None:
                skipped["no metadata"] += 1
                continue
            a_type = find_value(m, ("type", "appliance_type"))
            if types and (a_type or "").lower() not in types:
                continue
            fs_text = str(find_value(m, ("sampling_frequency", "sampling frequency", "fs")) or "30000")
            fs = float(re.sub(r"[^0-9.]", "", fs_text) or 30000)
            try:
                i, v = read_two_columns(zf.read(member))
                f = waveform_features(i, v, fs)
            except Exception as exc:                       # one broken file must not stop the rest
                skipped[f"unreadable ({type(exc).__name__})"] += 1
                continue
            rows.append({"dataset": "PLAID", "file": Path(member).name, "appliance_type": a_type,
                         "load_type": load_type(a_type, rules),
                         "location": find_value(m, ("location", "house", "location_id")),
                         "status": find_value(m, ("status", "operating_mode", "mode", "state")),
                         "fs_hz": fs, **f})
            if no % 100 == 0:
                print(f"  {no}/{len(members)}")
    df = pd.DataFrame(rows)
    Path(out_csv).parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_csv, index=False, float_format="%.5g")
    print(f"Wrote {len(df)} rows to {out_csv}")
    for reason, count in skipped.items():
        print(f"  skipped {count}: {reason}")
    if len(df):
        print(df.groupby(["load_type", "appliance_type"]).size().rename("recordings").to_string())
    return df


# ---------------------------------------------------------------- downloads

def figshare_files(article: dict, wanted=PLAID_FILES) -> tuple[list[dict], list[str]]:
    files = {f["name"]: f for f in article.get("files", [])}
    return [files[w] for w in wanted if w in files], [w for w in wanted if w not in files]


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


HEADERS = {"User-Agent": "Mozilla/5.0 (campus-power-monitor; TH Koeln student project; research download)"}


def download(url: str, dest: Path, size: int | None = None, md5: str | None = None) -> Path:
    import requests
    if dest.exists() and (size is None or dest.stat().st_size == size):
        print(f"  have {dest.name} already")
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with requests.get(url, stream=True, timeout=60, headers=HEADERS) as r:
        r.raise_for_status()
        done = 0
        with open(part, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                done += len(chunk)
                if size:
                    print(f"\r  {dest.name}: {done / 1e6:,.0f} of {size / 1e6:,.0f} MB", end="", flush=True)
    print()
    if md5 and _md5(part) != md5:
        raise RuntimeError(f"{dest.name}: checksum does not match, download it again")
    part.replace(dest)
    return dest


def plaid_download(folder: Path, yes: bool = False) -> None:
    import requests
    by_hand = (f"Download by hand instead: open https://doi.org/10.6084/m9.figshare.{PLAID_ARTICLE} in your "
               f"browser and save {' and '.join(PLAID_FILES)} into {folder}")
    url = FIGSHARE_API.format(PLAID_ARTICLE)
    print(f"Asking figshare for the file list: {url}")
    try:
        r = requests.get(url, timeout=60, headers=HEADERS)
        r.raise_for_status()
        article = r.json()
    except Exception as exc:
        raise SystemExit(f"figshare did not answer ({exc}).\n{by_hand}")
    found, missing = figshare_files(article)
    for f in article.get("files", []):
        print(f"  {f['name']:<28} {f.get('size', 0) / 1e6:>9,.0f} MB")
    if missing:
        raise SystemExit(f"Not on figshare (any more?): {', '.join(missing)}.\n{by_hand}")
    todo = sum(f.get("size", 0) for f in found if not (folder / f["name"]).exists())
    if todo > 300e6 and not yes and sys.stdin.isatty():
        if input(f"Download {todo / 1e9:.1f} GB into {folder}? [y/N] ").strip().lower() not in ("y", "yes", "j", "ja"):
            raise SystemExit("Stopped. Nothing was downloaded.")
    for f in found:
        try:
            download(f["download_url"], folder / f["name"], f.get("size"), f.get("computed_md5") or None)
        except Exception as exc:
            raise SystemExit(f"Download of {f['name']} failed ({exc}).\n{by_hand}")
    print("Done. Next: python nilm/public_data.py plaid")


def parse_days(text: str) -> list[dt.date]:
    a, _, b = text.partition(":")
    start = dt.date.fromisoformat(a)
    end = dt.date.fromisoformat(b) if b else start
    return [start + dt.timedelta(days=d) for d in range((end - start).days + 1)]


def blond_rsync_filters(days: list[dt.date], with_clear: bool = True, subset: str = "BLOND-50") -> list[str]:
    """rsync rules that take only the 1-second summary files (a few MB per unit and day) and the
    appliance log, and skip the raw data (about 39 TB)."""
    rules = ["--include=/appliance_log.json", f"--include=/{subset}/"]
    for d in days:
        rules += [f"--include=/{subset}/{d}/", f"--include=/{subset}/{d}/medal-*/",
                  f"--include=/{subset}/{d}/medal-*/summary-{d}-medal-*.hdf5"]
        if with_clear:
            rules += [f"--include=/{subset}/{d}/clear/", f"--include=/{subset}/{d}/clear/summary-{d}-clear.hdf5"]
    return rules + ["--exclude=*"]


def blond_download(folder: Path, days: list[dt.date], source: str, password: str,
                   with_clear: bool, list_only: bool) -> int:
    if not list_only and any(not (BLOND_50[0] <= d <= BLOND_50[1]) for d in days):
        print(f"Note: BLOND-50 covers {BLOND_50[0]} to {BLOND_50[1]}. Days outside will be empty.")
    cmd = ["rsync", "--list-only", source] if list_only else \
          ["rsync", "-av", "--prune-empty-dirs", *blond_rsync_filters(days, with_clear), source, str(folder) + "/"]
    print(" ".join(cmd))
    env = dict(os.environ, RSYNC_PASSWORD=password)
    folder.mkdir(parents=True, exist_ok=True)
    try:
        rc = subprocess.run(cmd, env=env).returncode
    except FileNotFoundError:
        print("rsync is not installed. In Ubuntu: sudo apt install rsync")
        return 1
    if rc != 0:
        print(f"\nrsync failed (code {rc}). The address is a guess based on how mediaTUM usually works.\n"
              f"Open {BLOND_PAGE} in your browser and use the download address shown there:\n"
              f"  python nilm/public_data.py blond-download --source <rsync address> --password <password> ...\n"
              f"Or download appliance_log.json and a few summary-*.hdf5 files by hand into {folder}")
    return rc


# ---------------------------------------------------------------- BLOND conversion

def read_appliance_log(path: str | Path) -> dict[int, list[tuple[pd.Timestamp, dict[int, dict]]]]:
    """appliance_log.json: {"<MEDAL sheet>": {"circuit_id": .., "entries": [{"timestamp":
    "2016-10-01T12-00-00", "socket_1": {"class_name", "appliance_name", "power"}, ...}]}}"""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out = {}
    for sheet, log in raw.items():
        m = re.search(r"medal\D*(\d+)", sheet, re.IGNORECASE) or re.search(r"(\d+)", sheet)
        if not m or not isinstance(log, dict):
            continue
        rows = []
        for e in log.get("entries", []):
            ts = pd.to_datetime(e.get("timestamp"), format="%Y-%m-%dT%H-%M-%S", errors="coerce")
            if pd.isna(ts):
                continue
            sockets = {int(sm.group(1)): val for key, val in e.items()
                       if (sm := re.fullmatch(r"socket_(\d+)", key)) and isinstance(val, dict)}
            rows.append((ts, sockets))
        out[int(m.group(1))] = sorted(rows, key=lambda r: r[0])
    return out


def read_summary(path: str | Path) -> tuple[dict, dict[str, np.ndarray]]:
    import h5py
    with h5py.File(path, "r") as f:
        attrs = {k: (val.decode() if isinstance(val, bytes) else val) for k, val in f.attrs.items()}
        data = {k: f[k][:] for k in f.keys() if isinstance(f[k], h5py.Dataset)}
    m = re.match(r"summary-(\d{4})-(\d{2})-(\d{2})-(.+)\.hdf5$", Path(path).name)
    if m:                                                  # fall back to the file name
        attrs.setdefault("year", int(m.group(1)))
        attrs.setdefault("month", int(m.group(2)))
        attrs.setdefault("day", int(m.group(3)))
        attrs.setdefault("name", m.group(4))
    return attrs, data


def summary_times(attrs: dict, n: int) -> tuple[pd.DatetimeIndex, pd.DatetimeIndex]:
    """(local, utc) time of every 1-second row. The rows are consecutive real seconds from the first
    sample after midnight, so we count in UTC. That keeps the two days with a clock change correct
    (23 and 25 hours long); local time is only used to look up the appliance log."""
    start = pd.Timestamp(int(attrs["year"]), int(attrs["month"]), int(attrs["day"])) \
        + pd.Timedelta(seconds=int(attrs.get("delay_after_midnight", 0)))
    start_utc = start.tz_localize(TZ, ambiguous=True, nonexistent="shift_forward").tz_convert("UTC")
    utc = start_utc + pd.to_timedelta(np.arange(n), unit="s")
    return utc.tz_convert(TZ).tz_localize(None), utc


def _labels(entries, socket: int, local: pd.DatetimeIndex):
    """class name, appliance name and nominal power booked to a socket, for every second."""
    n = len(local)
    if not entries:
        return np.full(n, EMPTY, dtype=object), np.full(n, EMPTY, dtype=object), np.full(n, np.nan)
    times = pd.DatetimeIndex([e[0] for e in entries])
    idx = times.searchsorted(local, side="right") - 1
    cls = np.array([e[1].get(socket, {}).get("class_name") for e in entries] + [None], dtype=object)
    app = np.array([e[1].get(socket, {}).get("appliance_name") for e in entries] + [None], dtype=object)
    pw = np.array([pd.to_numeric(e[1].get(socket, {}).get("power"), errors="coerce") for e in entries] + [np.nan])
    idx = np.where(idx < 0, len(entries), idx)             # before the first entry: unknown
    cls, app = cls[idx], app[idx]
    cls[pd.isna(cls)] = EMPTY                              # socket empty or not booked
    app[pd.isna(app)] = EMPTY
    return cls, app, pw[idx]


def convert_summary(path, log, rules, out_root: Path) -> tuple[str, pd.DataFrame | None]:
    attrs, data = read_summary(path)
    name = str(attrs["name"]).lower()
    n = len(next(iter(data.values())))
    local, utc = summary_times(attrs, n)
    day = f"{int(attrs['year']):04d}-{int(attrs['month']):02d}-{int(attrs['day']):02d}"
    folder = out_root / f"date={day}"
    folder.mkdir(parents=True, exist_ok=True)
    keep = ~utc.isna()

    if name == "clear":                                    # whole office floor, 3 phases: real background load
        wide = {"ts": utc[keep]}
        for key in sorted(data):
            if key != "mains_frequency":
                vals = data[key][keep].astype("float32")
                wide[key] = vals
        wide["f_hz"] = data["mains_frequency"][keep].astype("float32") if "mains_frequency" in data else np.nan
        pd.DataFrame(wide).to_parquet(folder / "clear.parquet", index=False)
        return name, None

    medal_no = int(re.search(r"(\d+)", name).group(1))
    v = data.get("voltage_rms", np.full(n, np.nan)).astype("float32")
    missing = ~(v > 50)                                     # the summary writes zeros where raw files were missing
    parts = []
    for socket in range(1, 7):
        if f"real_power{socket}" not in data:
            continue
        cls, app, pw = _labels(log.get(medal_no, []), socket, local)
        p = data[f"real_power{socket}"].astype("float32")
        s = data[f"apparent_power{socket}"].astype("float32")
        pf = data.get(f"power_factor{socket}", np.full(n, np.nan)).astype("float32")
        i = data.get(f"current_rms{socket}", np.full(n, np.nan)).astype("float32")
        bad = missing | ~keep
        df = pd.DataFrame({"ts": utc, "medal": np.int16(medal_no), "socket": np.int8(socket),
                           "p_w": np.where(bad, np.nan, p), "s_va": np.where(bad, np.nan, s),
                           "pf": np.where(bad | (s < 1), np.nan, pf), "i_rms": np.where(bad, np.nan, i),
                           "v_rms": np.where(bad, np.nan, v), "class_name": cls, "appliance_name": app,
                           "nominal_w": pw})
        parts.append(df[keep])
    long = pd.concat(parts, ignore_index=True)
    names = long[["class_name", "appliance_name"]].drop_duplicates()
    lt = {(c, a): load_type([c, a], rules) for c, a in names.itertuples(index=False)}
    long["load_type"] = [lt[(c, a)] for c, a in zip(long["class_name"], long["appliance_name"])]
    for col in ("p_w", "s_va", "pf", "i_rms", "v_rms", "nominal_w"):
        long[col] = long[col].astype("float32")
    long.to_parquet(folder / f"{name}.parquet", index=False)
    return name, long


def socket_stats(long: pd.DataFrame, rng: np.random.Generator, sample: dict) -> list[dict]:
    """Per socket and booked appliance: seconds with data, seconds on, number of switch-ons."""
    rows = []
    for key, g in long.groupby(["medal", "socket", "class_name", "appliance_name"], dropna=False, sort=False):
        p = g["p_w"].to_numpy()
        ok = ~np.isnan(p)
        on = (np.nan_to_num(p) > ON_W).astype(float)
        smooth = pd.Series(on).rolling(5, center=True, min_periods=1).median().to_numpy() > 0.5
        starts = int(np.count_nonzero(np.diff(smooth.astype(int)) == 1))
        p_on, pf_on = p[ok & (p > ON_W)], g["pf"].to_numpy()[ok & (p > ON_W)]
        if len(p_on):
            pick = rng.choice(len(p_on), size=min(2000, len(p_on)), replace=False)
            sample.setdefault(key, []).append(np.stack([p_on[pick], pf_on[pick]]))
        rows.append({"medal": key[0], "socket": key[1], "class_name": key[2], "appliance_name": key[3],
                     "load_type": g["load_type"].iloc[0], "nominal_w": g["nominal_w"].iloc[0],
                     "hours_with_data": ok.sum() / 3600, "hours_on": (ok & (p > ON_W)).sum() / 3600,
                     "switch_ons": starts})
    return rows


def blond_convert(src: Path, out_root: Path, appliances_csv: Path, rules) -> pd.DataFrame:
    logs = sorted(src.rglob("appliance_log*.json"))
    if not logs:
        raise SystemExit(f"No appliance_log.json under {src}. It says which device was in which socket. "
                         f"Download it from {BLOND_PAGE}")
    log = read_appliance_log(logs[0])
    files = sorted(src.rglob("summary-*.hdf5"))
    if not files:
        raise SystemExit(f"No summary-*.hdf5 files under {src}")
    print(f"Appliance log: {logs[0].name}, {len(log)} MEDAL units. Summary files: {len(files)}")
    rng = np.random.default_rng(2026)
    stats, sample = [], {}
    for no, path in enumerate(files, start=1):
        try:
            name, long = convert_summary(path, log, rules, out_root)
        except Exception as exc:
            print(f"  skipped {path.name}: {type(exc).__name__}: {exc}")
            continue
        if long is not None:
            stats += socket_stats(long, rng, sample)
        print(f"  {no}/{len(files)} {path.name}")
    if not stats:
        raise SystemExit("No MEDAL summary could be converted. Run: python nilm/public_data.py inspect " + str(files[0]))
    st = pd.DataFrame(stats)
    keys = ["medal", "socket", "class_name", "appliance_name"]
    agg = st.groupby(keys, dropna=False).agg(load_type=("load_type", "first"), nominal_w=("nominal_w", "first"),
                                             hours_with_data=("hours_with_data", "sum"),
                                             hours_on=("hours_on", "sum"), switch_ons=("switch_ons", "sum")).reset_index()
    med_p, p95_p, med_pf = [], [], []
    for key in agg[keys].itertuples(index=False):
        arr = np.concatenate(sample[tuple(key)], axis=1) if tuple(key) in sample else np.empty((2, 0))
        med_p.append(np.median(arr[0]) if arr.shape[1] else np.nan)
        p95_p.append(np.percentile(arr[0], 95) if arr.shape[1] else np.nan)
        med_pf.append(np.nanmedian(arr[1]) if arr.shape[1] and not np.all(np.isnan(arr[1])) else np.nan)
    agg["median_p_on_w"], agg["p95_p_on_w"], agg["median_pf_on"] = med_p, p95_p, med_pf
    agg = agg[(agg["class_name"] != EMPTY) | (agg["hours_on"] > 0)]
    agg = agg.sort_values(["load_type", "class_name", "appliance_name"], na_position="last")
    appliances_csv.parent.mkdir(parents=True, exist_ok=True)
    agg.to_csv(appliances_csv, index=False, float_format="%.4g")
    print(f"Wrote {appliances_csv}: {len(agg)} socket bookings")
    other = sorted({str(c) for c, lt in zip(agg["class_name"], agg["load_type"]) if lt == "other" and c != EMPTY})
    if other:
        print("Load type 'other' (add a line to nilm/load_types.csv if you know the type): " + ", ".join(other))
    return agg


# ---------------------------------------------------------------- inspect

def inspect(path: Path, out=sys.stdout) -> None:
    def say(text=""):
        print(text, file=out)

    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.is_file())
        by_suffix = defaultdict(int)
        for p in files:
            by_suffix[p.suffix.lower()] += 1
        say(f"{path}: {len(files)} files " + ", ".join(f"{k or '(none)'}: {c}" for k, c in sorted(by_suffix.items())))
        for p in files[:15]:
            say(f"  {p.relative_to(path)}  {p.stat().st_size / 1e6:.2f} MB")
        return
    suffix = path.suffix.lower()
    say(f"{path.name}: {path.stat().st_size / 1e6:.2f} MB")
    if suffix == ".json":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            keys = list(raw)
            say(f"dict with {len(keys)} keys, first: {keys[:8]}")
            say("first entry: " + json.dumps(raw[keys[0]], default=str)[:1500] if keys else "(empty)")
        elif isinstance(raw, list):
            say(f"list with {len(raw)} items, first: " + json.dumps(raw[0], default=str)[:1500] if raw else "empty list")
    elif suffix in (".hdf5", ".h5"):
        import h5py
        with h5py.File(path, "r") as f:
            say("attributes: " + ", ".join(f"{k}={f.attrs[k]!r}" for k in f.attrs))

            def show(name, obj):
                if isinstance(obj, h5py.Dataset):
                    say(f"  {name}  shape={obj.shape} dtype={obj.dtype}  first={obj[:3] if obj.ndim else obj[()]}")
            f.visititems(show)
    elif suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            say(f"{len(names)} files, first: {names[:10]}")
            first_csv = next((n for n in names if n.lower().endswith(".csv")), None)
            if first_csv:
                with zf.open(first_csv) as fh:
                    say(f"start of {first_csv}:")
                    for _ in range(4):
                        say("  " + fh.readline().decode("utf-8", "replace").rstrip())
    elif suffix == ".parquet":
        df = pd.read_parquet(path)
        say(f"{len(df)} rows\n{df.dtypes.to_string()}\n{df.head().to_string()}")
    else:
        with open(path, "rb") as fh:
            for _ in range(5):
                say("  " + fh.readline().decode("utf-8", "replace").rstrip())


# ---------------------------------------------------------------- command line

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Public NILM data: PLAID and BLOND (runs on your laptop)")
    ap.add_argument("--types-file", default=str(Path(__file__).with_name("load_types.csv")))
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("plaid-download", help="download PLAID 2018 metadata and submetered.zip from figshare")
    a.add_argument("--folder", default="data/public/plaid")
    a.add_argument("--yes", action="store_true", help="do not ask before a large download")
    a = sub.add_parser("plaid", help="features per PLAID recording")
    a.add_argument("--folder", default="data/public/plaid")
    a.add_argument("--out", default="data/public/plaid_features.csv")
    a.add_argument("--types", default="", help="only these appliance types, comma separated, e.g. Heater,Hairdryer")
    a = sub.add_parser("blond-download", help="rsync only the BLOND 1-second summary files and the appliance log")
    a.add_argument("--folder", default="data/public/blond")
    a.add_argument("--days", default="2017-03-20:2017-03-26", help="first:last day, e.g. 2017-03-20:2017-03-26")
    a.add_argument("--source", default=BLOND_RSYNC, help="rsync address from the mediaTUM page")
    a.add_argument("--password", default=BLOND_PASSWORD)
    a.add_argument("--no-clear", action="store_true", help="skip the whole-floor (CLEAR) summaries")
    a.add_argument("--list", action="store_true", help="only list the top folder of the data set")
    a = sub.add_parser("blond", help="BLOND summaries -> labelled 1-second data per socket")
    a.add_argument("--folder", default="data/public/blond")
    a.add_argument("--out", default="data/public/blond_1s")
    a.add_argument("--appliances", default="data/public/blond_appliances.csv")
    a = sub.add_parser("inspect", help="show what is inside a downloaded file or folder")
    a.add_argument("path")
    args = ap.parse_args(argv)

    if args.cmd == "inspect":
        inspect(Path(args.path))
        return 0
    if args.cmd == "plaid-download":
        plaid_download(Path(args.folder), args.yes)
        return 0
    if args.cmd == "blond-download":
        return blond_download(Path(args.folder), parse_days(args.days), args.source, args.password,
                              not args.no_clear, args.list)
    rules = load_type_rules(args.types_file)
    if args.cmd == "plaid":
        folder = Path(args.folder)
        metas = sorted(folder.glob("metadata_submetered*.json")) or sorted(folder.glob("*.json"))
        zips = sorted(folder.glob("submetered*.zip")) or sorted(folder.glob("*.zip"))
        if not metas or not zips:
            raise SystemExit(f"Need the metadata json and the zip file in {folder}. Run plaid-download first.")
        types = {t.strip().lower() for t in args.types.split(",") if t.strip()} or None
        plaid_features(metas[0], zips[0], args.out, rules, types)
        return 0
    if args.cmd == "blond":
        blond_convert(Path(args.folder), Path(args.out), Path(args.appliances), rules)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
