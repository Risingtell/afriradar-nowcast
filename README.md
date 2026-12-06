# AfriRadar Nowcast

A Bittensor subnet where miners nowcast the size and week-to-date yield of every Nigerian money
market fund for the week that just ended, two weeks before the regulator publishes it. Validators
score each forecast against SEC Nigeria's own weekly report and pay only for skill above the last
published figures.

Work in progress for the 2026 Bittensor Global Hackathon (Track 1, Build a Subnet).

## Run the tests and the replay

```
python -m venv .venv
.venv/Scripts/python -m pip install -e .[test]     # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m nowcast.replay
```

`data/labels.json` holds the money market targets from every SEC weekly report since 3 January 2025,
parsed by `nowcast/sec.py` with each file checked against its SHA-256.
