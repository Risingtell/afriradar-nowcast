# AfriRadar Nowcast

A Bittensor subnet that tells Nigerian savers and fund managers where money market funds stand
**two weeks before the regulator publishes it.**

Nigeria's 53 money market funds hold 7.3 trillion naira in 973,572 unitholder accounts (SEC's report
for the week of 11 December 2026). SEC Nigeria publishes each fund's size and yield once a week, but
the file for a week arrives 10 to 12 days late.
On this subnet, miners forecast every fund's size and week-to-date yield for the week that just
ended. When SEC's file lands, validators score each forecast against it and pay only for skill
above the obvious guess, which is "same as the last published week".

Built for the 2026 Bittensor Global Hackathon, Track 1 (Build a Subnet). The mechanism and every
attack we know of: [docs/mechanism.md](docs/mechanism.md). The market and go-to-market:
[docs/gtm.md](docs/gtm.md).

**Live dashboard:** [risingtell.github.io/afriradar-nowcast](https://risingtell.github.io/afriradar-nowcast/)
shows this week's nowcast, the latest scored week and every miner's status, score and weight,
read straight from the validator's record.

## How a week works

1. **Miners forecast.** Before Friday 23:59 (Lagos time) a miner writes its forecast for every fund,
   encrypts it with a fresh key and posts two records on chain: the file's content address (IPFS CID)
   in the clear, and the file key in a timelocked record set to the first drand round after the
   cutoff. Nobody, not even the miner, can open the key early, and the chain opens it on its own, so
   a miner can neither copy others nor hold its own forecast back. A key posted in the clear is not
   accepted: the forecast scores -1.
2. **Validators collect and open.** Validators fetch each file during the window and keep a copy.
   Right after the cutoff the chain reveals the keys and validators open every file.
3. **SEC publishes, validators score.** The subnet owner's job reads SEC's new weekly report, adds it
   to `data/labels.json` and posts the week's fingerprint on chain (SEC file hash, parser version,
   label hash). That block fixes when the week became public, which fixes the baseline for every
   later week. Anyone can re-derive a week's label from SEC's own file with `python -m nowcast verify`.
4. **Weights.** Each week's score is skill against the baseline, clipped to [-1, 1]: 60% fund size,
   40% yield. A missing or unopenable forecast scores -1. Weights follow an 8-week rolling score;
   new miners with complete forecasts share a 5% probation pool; weight nobody earned goes to the
   owner hotkey and is burned.

## Live on testnet: subnet 696

The subnet is live on Bittensor testnet, and every role runs on a timer with no laptop involved.
Watch it on the [live dashboard](https://risingtell.github.io/afriradar-nowcast/).

- **Owner:** has published SEC's weeks of 27 November, 4 December and 11 December 2026 as on-chain
  manifests.
- **Reference miner:** sealed its forecasts for the weeks of 11 December (52 funds) and 18 December
  (53 funds), each as a file record plus a timelocked key.
- **Chain:** revealed each key by itself at its drand round (34742193 for 11 December, 34943793 for
  18 December), with no action from the miner.
- **Validator:** opened both files, checked them against their on-chain CIDs and accepted every forecast.
  It runs every hour.
- **First live score:** SEC's file for the week of 11 December reached the owner's job on 21 December.
  The validator scored the reference miner +0.035 for that week, a little better than the baseline, and
  moved its weight from the 5% probation share to 100%, as the only miner with a positive rolling score.
- **Two adversaries we run ourselves:** from the week of 25 December, uid 4 (copycat) re-posts the
  reference miner's sealed forecast byte for byte before each cutoff, file record and timelocked key,
  and uid 5 (lazy) resubmits the last published figures. Both are ours, run by this repository's
  workflow, so the defences can be checked on chain: the copycat's copy never opens under its own
  hotkey, so it scores -1, and the lazy miner scores exactly 0.

| uid | Role | Hotkey |
|---|---|---|
| 0 | Owner (publishes SEC's weeks) | `5CXYpg5ePiYn8puHJqU7vEyQiA8EJc8H4YM1TMsePGpBpLrw` |
| 1 | Validator | `5CiYdPPVA73jAyVZZLMzec4Bnue7nv8zPS7L29RCwNBd5KUh` |
| 2 | Reference miner | `5ERyTuPJsQ9g3oxmCNYKicFZ6WvdAgqXkTkxNwG2vY1eKxTD` |
| 4 | Copycat (our own adversary) | `5HN1BxPvEf4qRc4KLkBjsae3Er8EeFV9w14fsx4jfwdpYJZV` |
| 5 | Lazy miner (our own adversary) | `5CSQz7KGnPCpAnEmAkWsMfsVJStpPpVR8g5uXvPKMYZVLiTY` |

`python -m nowcast status --netuid 696` shows the current state, and the validator's record is on the
[`ops` branch](https://github.com/Risingtell/afriradar-nowcast/blob/ops/validator/state.json). Because SEC
publishes 10 to 12 days late, a live week is scored 10 to 12 days after it closes, so the replay below
covers many more weeks than the live run so far. The jobs run on GitHub Actions, started on time by a
small Cloudflare Worker ([`timer/`](timer/)).

## Evidence: 97 weeks replayed on real SEC data

`python -m nowcast.replay` runs the full mechanism over every SEC weekly report from
24 January 2025 to 27 November 2026 (output: `data/replay/summary.json`):

| Miner | Mean weekly score | Weeks beating the baseline | Mean weight |
|---|---|---|---|
| insider (stands in for better information) | +0.693 | 100% | 82.5% |
| reference model (`nowcast/models.py`) | +0.041 | 73% | 5.1% |
| withholder (skips 30% of weeks) | -0.024 | 58% | 9.0% |
| late joiner | +0.014 | 63% | 1.3% |
| noisy (reference model plus random error) | -0.200 | 8% | 0% |
| stale (sends the week before the baseline) | -0.287 | 0% | 0% |
| five sybils | -0.375 to -0.401 | 0% | 0% |

Better information wins most of the weight, copying the baseline earns nothing, and noise is paid
nothing. A six-week run on an in-memory chain (`tests/test_loop.py`) checks the cheats end to end:
withholding, a wrong reveal round, a key posted in the clear, re-posting another miner's file record
and replaying its sealed records byte for byte all score -1 every week, resubmitting the baseline
scores exactly 0, and a miner that only ever posts late never earns any weight. Every attack we know
of, its defence and the test that shows it: [docs/mechanism.md](docs/mechanism.md).

## Run it

```
python -m venv .venv
.venv/bin/python -m pip install -e ".[test]"        # Windows: .venv\Scripts\python
.venv/bin/python -m pytest -q                        # 92 tests
.venv/bin/python -m nowcast.replay                   # the table above
```

On a Bittensor network (Linux or macOS; `pip install -e ".[chain]"`):

```
python -m nowcast mine     --netuid N --wallet W --files-dir out --url-base https://your.host/out
python -m nowcast validate --netuid N --wallet W
python -m nowcast publish  --netuid N --wallet OWNER       # subnet owner only
python -m nowcast status   --netuid N
```

To validate on testnet subnet 696, follow [docs/VALIDATOR.md](docs/VALIDATOR.md) (about ten minutes).

`.github/workflows/subnet.yml` runs the owner job, a reference miner, a validator and our two test
adversaries on GitHub's free runners once the repository variable `NETUID` and the wallet secrets are set.

## Layout

| Path | What it does |
|---|---|
| `nowcast/sec.py` | Parser for SEC Nigeria's weekly NAV workbook |
| `nowcast/labels.py`, `dataset.py` | Weekly targets and their fingerprints; `data/labels.json` |
| `nowcast/weeks.py` | Week calendar, cutoffs and drand rounds |
| `nowcast/seal.py`, `forecast.py` | Sealed forecast files and on-chain record formats |
| `nowcast/scoring.py`, `models.py` | Skill scores, rolling scores, weights, reference model |
| `nowcast/miner.py`, `validator.py` | The miner and the validator |
| `nowcast/live.py` | Owner job and on-chain week dating |
| `nowcast/chain.py`, `store.py` | Bittensor SDK adapter and a hardened file fetcher |
| `nowcast/replay.py` | The 97-week replay |
| `nowcast/adversary.py` | The copycat we run against our own subnet |
| `nowcast/backup.py` | Lets a late GitHub backup run stand down when the timer already ran its slot |
| `docs/mechanism.md` | Every attack we know of, its defence and its evidence |
| `docs/index.html` | The live dashboard, served by GitHub Pages |

## Hackathon disclosure

- **Hackathon:** 2026 Bittensor Global Hackathon, Track 1 (Build a Subnet).
- **Built during the hackathon (to be judged):** everything in this repository. That covers the
  subnet design, sealed forecasts with the timelocked key the chain reveals, the miner, validator and
  owner jobs, scoring and weights, the chain adapter, the 97-week replay, the Cloudflare timer, the
  tests and the docs. First commit 6 December 2026; testnet subnet 696 registered 9 December 2026.
  Not forked from a template.
- **Prior work by the team:** [AfriRadar](https://www.afriradar.com), our existing site that tracks
  Nigerian money market funds from SEC Nigeria's weekly reports. Two things come from it: the SEC
  report parser in `nowcast/sec.py`, copied in with its checks unchanged so every validator reads
  SEC's file the same way, and the weekly fund history behind the replay in `data/labels.json`,
  which AfriRadar has collected since January 2025.

## Data and licence

Targets come from SEC Nigeria's public weekly reports; each file is checked against its SHA-256.
Code under the MIT licence. Part of [AfriRadar](https://www.afriradar.com), which tracks African
investment funds.
