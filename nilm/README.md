# NILM – public data

`public_data.py` downloads and prepares two public data sets for the device types we can't measure ourselves. They're only used to **learn** from. Every result in the report comes from our own recordings.

| Data set | What | We use |
|---|---|---|
| **PLAID** | 17 appliance types, short 30 kHz recordings of single devices, US homes (120 V, 60 Hz) | Features per recording (P, Q, PF, harmonics) |
| **BLOND** | Office floor in Germany (230 V, 50 Hz) | Only the ready-made 1-second summary files |

`load_types.csv` maps device names to load types (resistive, motor, electronic, ballast, other). It's used for our own devices, PLAID and BLOND alike.

## Commands (run from the repository root)
```
pip install numpy pandas h5py pyarrow
python nilm/public_data.py plaid-download        # metadata + submetered.zip -> data/public/plaid/
python nilm/public_data.py plaid                 # features -> data/public/plaid_features.csv
python nilm/public_data.py blond-download --source <rsync address> --password <password> --days 2017-03-20:2017-03-26
python nilm/public_data.py blond                 # -> data/public/blond_1s/ and data/public/blond_appliances.csv
python nilm/public_data.py inspect <file or folder>
python -m pytest nilm                            # tests (28)
```

- The rsync address and password for BLOND come from the data set's page on mediaTUM.
- Downloaded data stays in `data/`, which git ignores.

## Our own model
- `lab_steps.csv`: all labelled switching steps from our lab days (22 Dec and 19 Nov 2026). Column `skip` = left out, with the reason.
- `train.py`: synthetic variations, random forest, k-nearest neighbours, logistic regression, k-means, scores and confusion matrix.
```
pip install scikit-learn matplotlib
python nilm/train.py
```
- Results: `results/scores.md`, `results/confusion_matrix.png`. The model for the dashboard is written to `dashboard/nilm_model.json`.
- The Pi only reads this file. It needs no scikit-learn and does not train.

## Daily analysis on the Pi
- `dashboard/daily.py` analyses every complete day once and saves `state/nilm/YYYY-MM-DD.json`. New rules or a new model: all days are analysed again.
- From these files the page makes the maintenance values (repeating loads, night use). Not real time on purpose.

## New lab tests
Add the labelled steps to `lab_steps.csv`, run `train.py`, look at the scores, then push. Never push a model without looking at the scores.
