"""Train and test the NILM model on our own switching tests. Runs on the laptop, never on the Pi.

    pip install scikit-learn matplotlib
    python nilm/train.py

Same idea as our earlier NILM project (PAC4200): few real tests -> synthetic variations for training -> random forest,
compared with k-nearest neighbours, logistic regression and k-means. Scores come from REAL steps only, and from places
that were left out of the training.

Reads   nilm/lab_steps.csv            labelled steps, 22 Dec 2026 (5 meters) and 19 Nov 2026 (R3105)
Writes  dashboard/nilm_model.json     the model for the dashboard (plain numbers, no scikit-learn needed there)
        nilm/results/                 scores.md, confusion matrix as CSV and picture
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from sklearn.ensemble import RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "dashboard"))
import devices as dv  # noqa: E402

F = list(dv.FEATURES)
CLASSES = ["heater", "lights", "projector"]
SEED, PER_STEP = 2026, 25
# how much a load of the same type may differ in size in another room (factor on the watts)
SIZE = {"heater": (0.5, 1.6), "lights": (0.7, 1.5), "projector": (0.8, 1.25)}


def table(steps: pd.DataFrame) -> pd.DataFrame:
    rows = [dv.features(dict(dp=r.dp, n_ph=r.n_ph, q_ratio=r.q_ratio, h_ratio=r.h_ratio,
                             dp_ph={"l1": r.dp_l1, "l2": r.dp_l2, "l3": r.dp_l3})) for r in steps.itertuples()]
    return pd.DataFrame(rows, columns=F, index=steps.index)


def synthesize(x: pd.DataFrame, y: pd.Series, seed: int = SEED) -> tuple[pd.DataFrame, pd.Series]:
    """Every real step -> PER_STEP variations: other size, slightly different reactive power and harmonics."""
    rng = np.random.default_rng(seed)
    xs, ys = [x], [y]
    for typ, g in x.groupby(y):
        v = g.loc[g.index.repeat(PER_STEP)].reset_index(drop=True)
        v["log_dp"] += np.log10(rng.uniform(*SIZE[typ], len(v)))
        v["share"] = (v["share"] + np.where(v["n_ph"] > 1, rng.normal(0, 0.05, len(v)), 0)).clip(0.34, 1.0)
        v["q_ratio"] += rng.normal(0, 0.01 if typ == "heater" else 0.03, len(v))
        v["h_ratio"] += rng.normal(0, 0.01 if typ == "heater" else 0.03, len(v))
        xs.append(v)
        ys.append(pd.Series(typ, index=v.index))
    return pd.concat(xs, ignore_index=True), pd.concat(ys, ignore_index=True)


def forest() -> RandomForestClassifier:
    return RandomForestClassifier(100, max_depth=8, min_samples_leaf=4, class_weight="balanced", random_state=0)


MODELS = {"Random forest": forest,
          "k-nearest neighbours (k=5)": lambda: make_pipeline(StandardScaler(), KNeighborsClassifier(5)),
          "Logistic regression": lambda: make_pipeline(StandardScaler(), LogisticRegression(class_weight="balanced", max_iter=2000))}


def leave_place_out(make, x, y, place) -> pd.Series:
    """Each place is tested by a model that never saw it. The projector exists in one place only: not tested here."""
    out = pd.Series(index=x.index, dtype=object)
    for p in place.unique():
        te = (place == p) & (y != "projector")
        xs, ys = synthesize(x[place != p], y[place != p])
        out[te] = make().fit(xs, ys).predict(x[te])
    return out.dropna()


def distance_limit(x: pd.DataFrame, y: pd.Series, place: pd.Series, scale: np.ndarray) -> float:
    """Largest distance of a tested step to the nearest step of another place, same type, plus 25 %."""
    far = []
    for i in x.index[y != "projector"]:
        o = x[(place != place[i]) & (y == y[i])]
        far.append(np.sqrt((((o - x.loc[i]) / scale) ** 2).sum(axis=1)).min())
    return float(np.quantile(far, 0.95) * 1.25)


def export(rf, x, limit: float, scale: np.ndarray, steps: pd.DataFrame, scores: dict) -> dict:
    trees = []
    for est in rf.estimators_:
        t = est.tree_
        s = t.value[:, 0, :] / t.value[:, 0, :].sum(axis=1, keepdims=True)
        trees.append(dict(left=t.children_left.tolist(), right=t.children_right.tolist(), feature=t.feature.tolist(),
                          threshold=[float(v) for v in t.threshold], share=np.round(s, 4).tolist()))
    loads: dict = {}
    cols = [f"d{a}_{p}" for a in "pq" for p in dv.PH]
    for (m, typ, place), g in steps.groupby(["meter", "type", "place"]):
        loads.setdefault(m, []).append(dict(type=typ, place=place, step=[round(float(v), 1) for v in g[cols].median()]))
    return dict(trained="22 Dec 2026 lab day", features=F, classes=list(rf.classes_), trees=trees,
                known=np.round(x.to_numpy(), 4).tolist(), scale=[float(v) for v in scale],
                max_distance=round(limit, 3), loads=loads, scores=scores)


def main():
    steps = pd.read_csv(HERE / "lab_steps.csv", keep_default_na=True)
    dec, nov = steps[steps.day == "2026-12-22"], steps[(steps.day == "2026-11-19") & steps.skip.isna()]
    x, y, place = table(dec), dec["type"], dec["place"]
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    lines = ["# NILM model: scores", "", "All scores are from real steps. Training uses synthetic variations of the real tests.", "",
             f"Real tests: {len(dec)} steps on 22 Dec 2026 (5 meters), {len(nov)} usable steps on 19 Nov 2026 (R3105).", "",
             "| Model | Place not seen in training (22 Dec) | Other day (19 Nov) |", "|---|---|---|"]
    # 19 Nov: harmonics were recorded for L1 only -> this test uses the four other features
    f4 = [c for c in F if c != "h_ratio"]
    xs, ys = synthesize(x, y)
    xn = table(nov)
    cm = None
    for name, make in MODELS.items():
        p = leave_place_out(make, x, y, place)
        ok, ok2 = int((p == y[p.index]).sum()), int((make().fit(xs[f4], ys).predict(xn[f4]) == nov["type"]).sum())
        lines.append(f"| {name} | {ok} of {len(p)} ({ok / len(p):.0%}) | {ok2} of {len(nov)} ({ok2 / len(nov):.0%}) |")
        if cm is None:
            scores = dict(place=[ok, len(p)], day=[ok2, len(nov)])
            cm = pd.crosstab(y[p.index], p).reindex(index=CLASSES[:2], columns=CLASSES, fill_value=0)
            scores["matrix"] = {i: [int(v) for v in r] for i, r in zip(cm.index, cm.to_numpy())}
    km = KMeans(3, n_init=10, random_state=0).fit(StandardScaler().fit_transform(x))
    pure = pd.crosstab(km.labels_, y).max(axis=1).sum()
    lines += ["", f"k-means (3 groups, without labels): {pure} of {len(x)} steps ({pure / len(x):.0%}) fall into a group of their own type.", "",
              "## Confusion matrix, random forest, place not seen in training", "", "| True | " + " | ".join(CLASSES) + " |", "|---|" + "---|" * 3]
    lines += [f"| {i} | " + " | ".join(str(v) for v in r) + " |" for i, r in zip(cm.index, cm.to_numpy())]
    scale = np.maximum(x.std().to_numpy(), 0.05)
    limit = distance_limit(x, y, place, scale)
    rf = forest().fit(xs, ys)
    imp = ", ".join(f"{n} {v:.0%}" for n, v in sorted(zip(F, rf.feature_importances_), key=lambda k: -k[1]))
    lines += ["", f"What the forest looks at: {imp}.", "", "## Limits", "",
              "- One kettle, one projector room. The projector is trained but not tested in a second room.",
              "- 5 of the 34 switches logged on 19 Nov were not matched to a step; 5 more are left out, the reason is in `lab_steps.csv` (column skip).",
              "- Not yet checked: how many of the names given on a normal lecture day are right."]
    (out / "scores.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    cm.to_csv(out / "confusion_matrix.csv")
    picture(cm, out / "confusion_matrix.png")
    model = export(rf, x, limit, scale, dec, scores)
    dv.MODEL_FILE.write_text(json.dumps(model, separators=(",", ":")), encoding="utf-8")
    dv.load_model.cache_clear()
    m = dv.load_model()                                 # the exported numbers must give the same answer as scikit-learn
    mine = np.array([dv.forest_votes(m, v) for v in x.to_numpy(np.float32)])
    assert np.abs(mine - rf.predict_proba(x)).max() < 0.002, "export differs from scikit-learn"
    print("\n".join(lines))
    print(f"\nnew-device limit {limit:.2f} · model file {dv.MODEL_FILE.stat().st_size // 1024} kB")


def picture(cm: pd.DataFrame, path: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    a = cm.to_numpy()
    fig, ax = plt.subplots(figsize=(6, 3.6))
    ax.imshow(a / a.sum(axis=1, keepdims=True), cmap="Blues", vmin=0, vmax=1, aspect="auto")
    for i in range(a.shape[0]):
        for j in range(a.shape[1]):
            ax.text(j, i, a[i, j], ha="center", va="center", fontsize=16, color="white" if a[i, j] / a[i].sum() > 0.5 else "#10232B")
    ax.set_xticks(range(len(cm.columns)), cm.columns)
    ax.set_yticks(range(len(cm.index)), cm.index)
    ax.set_xlabel("Model says")
    ax.set_ylabel("Really switched")
    ax.set_title("Random forest, place not seen in training (22 Dec)", fontsize=11)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    main()
