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

## Next
- Event detection on our 1-s P and Q per phase.
- Features, classification and regression on our labelled switching sessions (`collector/switchlog.py`).
