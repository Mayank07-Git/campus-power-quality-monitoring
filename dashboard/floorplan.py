"""Floor plan page: where each meter is and which rooms it supplies (energy view, no network topology).

Two small files hold everything about places:
- floors.json     the drawing: rooms, corridors, stairs, atria per floor (schematic, traced once)
- locations.json  the meters: room, floor, rooms they supply
Code only draws. A new floor or a confirmed supply list is a change to those files, not to the code.
"""
from __future__ import annotations

import json
from pathlib import Path

import plotly.graph_objects as go

HERE = Path(__file__).resolve().parent
LOCATIONS = HERE / "locations.json"
FLOORS = HERE / "floors.json"

# dashboard colours (assets/style.css)
INK, INK3, PAPER, CARD, LINE = "#10232B", "#5C6B70", "#F4F5F0", "#FBFBF8", "#C9CEC4"
CORRIDOR, STAIR, VOID = "#E3E8E1", "#C9D3CC", "#EEF0EA"
OK, BAD, GREY, ACCENT = "#1F6B3A", "#9F1D20", "#8A968F", "#F0B429"


# ---- reading and checking --------------------------------------------------------------------
def load_json(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_floors(path: str | Path = FLOORS) -> dict:
    fl = load_json(path)
    for key, floor in fl["floors"].items():
        for r in floor["rooms"]:
            if r["row"] not in fl["rows"] or not r["x0"] < r["x1"]:
                raise ValueError(f"{key}: bad room {r}")
    return fl


def load_locations(path: str | Path = LOCATIONS, floors: dict | None = None) -> dict:
    loc = load_json(path)
    floors = floors or load_floors()
    for m in loc["meters"]:
        if m["plan"] not in floors["floors"]:
            raise ValueError(f"meter {m['id']}: unknown floor {m['plan']}")
        if find_room(floors["floors"][m["plan"]], room_id(m["room"])) is None:
            raise ValueError(f"meter {m['id']}: room {m['room']} is not on {m['plan']}")
    return loc


# ---- small helpers ---------------------------------------------------------------------------
def room_id(room: str) -> str:
    """'2.115' -> '2115' (the plan writes room numbers without the dot)."""
    return room.replace(".", "")


def find_room(floor: dict, rid: str) -> dict | None:
    return next((r for r in floor["rooms"] if r["id"] == rid), None)


def room_box(fl: dict, r: dict) -> tuple[float, float, float, float]:
    y0, y1 = fl["rows"][r["row"]]
    return r["x0"], y0, r["x1"], y1


def meters_on(loc: dict, key: str) -> list[dict]:
    return [m for m in loc["meters"] if m["plan"] == key]


def meter_color(m: dict, online: set[str]) -> str:
    if not m.get("released", True):
        return GREY
    return OK if m["id"] in online else BAD


def rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return f"rgba({r},{g},{b},{alpha})"


def marker_size(kw: float | None) -> float:
    """Dot grows with power, so the energy picture shows at a glance."""
    if kw is None or kw != kw:
        return 16
    return 16 + min(abs(kw), 60) * 0.5


def supplied_by(loc: dict, key: str, field: str = "supplies") -> dict[str, dict]:
    """room id -> meter that supplies it. field 'supplies': confirmed by the electricians;
    'supplies_test': found by our own socket test (kettle on a socket of that room showed up on this meter)."""
    out = {}
    for m in meters_on(loc, key):
        for room in m.get(field) or []:
            out[room_id(room)] = m
    return out


def meter_hover(m: dict, kw: float | None, online: set[str]) -> str:
    lines = [f"<b>{m['id']}</b> · room {m['room']}", m.get("place", "")]
    if not m.get("released", True):
        lines.append("not released for reading")
    elif m["id"] in online:
        lines.append(f"P now: {kw:.1f} kW" if kw is not None and kw == kw else "P now: –")
    else:
        lines.append("no data for more than 5 min")
    sup = m.get("supplies") or []
    lines.append("supplies: " + (", ".join(sup) if sup else "to be confirmed by the electricians"))
    if m.get("supplies_test"):
        lines.append("socket test: " + ", ".join(m["supplies_test"]))
    return "<br>".join(x for x in lines if x)


# ---- drawing ---------------------------------------------------------------------------------
def add_areas(f: go.Figure, floor: dict) -> None:
    """Corridors, atria: the background of the floor."""
    for a in floor.get("areas", []):
        fill = {"corridor": CORRIDOR, "void": VOID}.get(a["kind"], CARD)
        dash = "dot" if a["kind"] == "void" else "solid"
        f.add_shape(type="rect", x0=a["x0"], x1=a["x1"], y0=a["y0"], y1=a["y1"], layer="below",
                    fillcolor=fill, line=dict(color=LINE, width=0.6, dash=dash))
        if a.get("label"):
            f.add_annotation(x=(a["x0"] + a["x1"]) / 2, y=(a["y0"] + a["y1"]) / 2, text=a["label"],
                             showarrow=False, font=dict(size=11, color=INK3))


def add_rooms(f: go.Figure, fl: dict, floor: dict, supply: dict, online: set[str], meter_rooms: set[str],
              tested: dict | None = None) -> None:
    """One rectangle per room; confirmed rooms tinted in their meter's colour, rooms from our socket test
    lighter with a dashed outline, meter rooms outlined."""
    tested = tested or {}
    for r in floor["rooms"]:
        x0, y0, x1, y1 = room_box(fl, r)
        dash = "solid"
        if r["kind"] == "stair":
            fill, line = STAIR, LINE
        elif r["id"] in meter_rooms:
            fill, line = rgba(ACCENT, 0.55), INK
        elif r["id"] in supply:
            fill, line = rgba(meter_color(supply[r["id"]], online), 0.30), meter_color(supply[r["id"]], online)
        elif r["id"] in tested:
            fill, line, dash = rgba(meter_color(tested[r["id"]], online), 0.14), meter_color(tested[r["id"]], online), "dash"
        else:
            fill, line = "#FFFFFF", LINE
        f.add_shape(type="rect", x0=x0, x1=x1, y0=y0, y1=y1, layer="below", fillcolor=fill,
                    line=dict(color=line, width=1.2 if r["id"] in meter_rooms else 0.8, dash=dash))


def label_trace(fl: dict, floor: dict, supply: dict) -> go.Scatter:
    """Room numbers (left out where a room is too narrow) plus a hover text per room."""
    xs, ys, txt, hov = [], [], [], []
    for r in floor["rooms"]:
        if not r["id"]:
            continue
        x0, y0, x1, y1 = room_box(fl, r)
        xs.append((x0 + x1) / 2)
        ys.append(y0 + 16)
        txt.append(r["id"] if x1 - x0 >= 34 else "")
        m = supply.get(r["id"])
        hov.append(f"room {r['id'][0]}.{r['id'][1:]}" + (f"<br>supplied by {m['id']}" if m else ""))
    return go.Scatter(x=xs, y=ys, mode="text", text=txt, textfont=dict(size=10, color=INK3),
                      hovertext=hov, hoverinfo="text", showlegend=False)


def meter_point(fl: dict, floor: dict, m: dict) -> tuple[float, float, int]:
    """Dot in the middle of the meter room, and which way its label goes (up for top rows, down for bottom rows)."""
    r = find_room(floor, room_id(m["room"]))
    x0, y0, x1, y1 = room_box(fl, r)
    return (x0 + x1) / 2, (y0 + y1) / 2 + 6, (-1 if r["row"].endswith("t") else 1)


def meter_label(m: dict, kw: float | None, online: set[str]) -> str:
    if not m.get("released", True):
        return f"<b>{m['id']}</b> · not released"
    if m["id"] not in online:
        return f"<b>{m['id']}</b> · no data"
    return f"<b>{m['id']}</b> · {kw:.1f} kW" if kw is not None and kw == kw else f"<b>{m['id']}</b>"


def add_meter_labels(f: go.Figure, fl: dict, floor: dict, ms: list[dict], kw_now: dict, online: set[str]) -> None:
    """A small tag outside the building, with a line to the dot: readable at any zoom."""
    for m in ms:
        x, y, way = meter_point(fl, floor, m)
        f.add_annotation(x=x, y=y, ax=0, ay=way * 58, text=meter_label(m, kw_now.get(m["id"]), online),
                         showarrow=True, arrowhead=0, arrowwidth=1, arrowcolor=INK3, standoff=10,
                         bgcolor="white", bordercolor=meter_color(m, online), borderwidth=1.5, borderpad=4,
                         font=dict(size=12, color=INK))


def meter_trace(fl: dict, floor: dict, ms: list[dict], kw_now: dict, online: set[str]) -> go.Scatter:
    pts = [meter_point(fl, floor, m) for m in ms]
    return go.Scatter(
        x=[p[0] for p in pts], y=[p[1] for p in pts], mode="markers",
        marker=dict(size=[marker_size(kw_now.get(m["id"])) for m in ms], color=[meter_color(m, online) for m in ms],
                    line=dict(color="white", width=2)),
        hovertext=[meter_hover(m, kw_now.get(m["id"]), online) for m in ms], hoverinfo="text", showlegend=False)


def plan_figure(loc: dict, fl: dict, key: str, kw_now: dict, online: set[str]) -> go.Figure:
    """One floor of building A: schematic rooms, supplied rooms tinted, one dot per meter."""
    floor = fl["floors"][key]
    ms = meters_on(loc, key)
    supply = supplied_by(loc, key)
    tested = supplied_by(loc, key, "supplies_test")
    f = go.Figure()
    add_areas(f, floor)
    add_rooms(f, fl, floor, supply, online, {room_id(m["room"]) for m in ms}, tested)
    f.add_trace(label_trace(fl, floor, supply))
    f.add_trace(meter_trace(fl, floor, ms, kw_now, online))
    add_meter_labels(f, fl, floor, ms, kw_now, online)
    f.add_annotation(x=20, y=10, text="North wing", showarrow=False, xanchor="left", font=dict(size=12, color=INK3))
    f.add_annotation(x=1105, y=720, text="South wing", showarrow=False, xanchor="left", font=dict(size=12, color=INK3))
    w, h = fl["canvas"]
    f.update_xaxes(range=[0, w], visible=False)
    f.update_yaxes(range=[h + 30, -10], visible=False, scaleanchor="x", scaleratio=1)
    f.update_layout(height=520, margin=dict(l=4, r=4, t=4, b=4), paper_bgcolor="rgba(0,0,0,0)",
                    plot_bgcolor="rgba(0,0,0,0)", dragmode="pan", hoverlabel=dict(align="left", bgcolor="white"),
                    font=dict(family="IBM Plex Sans, Arial"))
    return f
