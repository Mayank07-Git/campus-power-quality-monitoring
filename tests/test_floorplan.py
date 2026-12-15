"""Floor plan page: drawing file, locations file, figure and page."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "dashboard"))

import floorplan  # noqa: E402
from data import METERS  # noqa: E402
from test_dashboard_platform import env, login, page  # noqa: E402,F401


def test_files_are_valid_and_every_meter_has_a_room():
    fl = floorplan.load_floors()
    loc = floorplan.load_locations(floors=fl)
    ids = {m["id"] for m in loc["meters"]}
    assert set(METERS) <= ids
    assert all(m["released"] is False for m in loc["meters"] if m["id"] not in METERS)
    for m in loc["meters"]:                                       # each meter room exists on its floor
        assert floorplan.find_room(fl["floors"][m["plan"]], floorplan.room_id(m["room"])) is not None


def test_meter_in_unknown_room_is_refused(tmp_path):
    loc = floorplan.load_json(floorplan.LOCATIONS)
    loc["meters"][0]["room"] = "9.999"
    p = tmp_path / "loc.json"
    p.write_text(json.dumps(loc))
    with pytest.raises(ValueError):
        floorplan.load_locations(p)


def test_supplied_rooms_are_tinted_and_hover_tells_the_meter():
    fl = floorplan.load_floors()
    loc = floorplan.load_locations(floors=fl)
    m = next(x for x in loc["meters"] if x["id"] == "R3105")
    m["supplies"] = ["3.101", "3.102"]
    f = floorplan.plan_figure(loc, fl, "A_3OG", {"R3105": 18.4}, {"R3105"})
    tinted = [s for s in f.layout.shapes if s.line.color == floorplan.OK]
    assert len(tinted) == 2
    rooms = f.data[0]
    assert "room 3.101<br>supplied by R3105" in rooms.hovertext
    tags = " ".join(a.text for a in f.layout.annotations)
    assert "R3105</b> · 18.4 kW" in tags and "R3214</b> · no data" in tags


def test_not_released_meter_never_shows_values():
    fl = floorplan.load_floors()
    loc = floorplan.load_locations(floors=fl)
    f = floorplan.plan_figure(loc, fl, "A_2OG", {"R2215": 99.0}, {"R2215"})
    tags = " ".join(a.text for a in f.layout.annotations)
    assert "R2215</b> · not released" in tags and "99" not in tags


def test_plan_page(env):
    app, _ds, _tmp = env
    e = app.server.test_client()
    login(e, "gast")
    txt = page(e, "/plan")
    assert "R3105" in txt and "3.105" in txt and "to be confirmed" in txt and "schematic" in txt
