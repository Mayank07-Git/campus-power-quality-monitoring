import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "collector"))
import switchlog as sl


def test_explicit_on_off_note_and_warning(tmp_path):
    keys = iter(["k1", "k1", "k0", "n 2204 wall left", "l", "q"])
    out, msgs = tmp_path / "log.csv", []
    sl.run(sl.parse_devices(sl.DEVICES), {"lights"}, out, read=lambda _: next(keys), write=msgs.append)
    rows = out.read_text().splitlines()[1:]
    assert [r.split(",")[2:] for r in rows] == [["kettle", "on"], ["kettle", "on"], ["kettle", "off"],
                                                ["-", "note: 2204 wall left"], ["lights", "off"]]
    assert any("already ON" in m for m in msgs)
