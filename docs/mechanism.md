# Incentive mechanism: attacks, defences and evidence

This is the mechanism as the code runs it (`nowcast/scoring.py`, `seal.py`, `validator.py`). Each attack
row names the defence and the test or live record that shows it. The design and its reasoning are in
the [proposal](https://risingtell.github.io/afriradar-nowcast/proposal.html).

## What a miner is paid for

Every week (named by its Friday) a miner forecasts each Nigerian money market fund's size and
week-to-date yield. SEC Nigeria publishes the true figures 10 to 12 days later.

- **Baseline:** the last week SEC had published at the cutoff. A miner is paid only for beating it.
- **Skill per target:** `(baseline error - miner error) / max(baseline error, floor)`, clipped to
  [-1, 1]. Size error is `|ln(forecast / truth)|`, floor 0.005 (0.5%). Yield error is the absolute
  difference in yield, floor 0.0005 (0.05 percentage points). The floors stop a fund that barely moved
  from turning a tiny improvement into a large score.
- **Week score:** 60% mean size skill plus 40% mean yield skill, every fund counted equally. A missing
  target scores -1, and so does every target of a forecast that cannot be opened.
- **Precision:** forecast and baseline are compared at the forecast file's precision (sizes to the
  kobo, yields to six decimals), so resubmitting the baseline scores exactly 0.
- **Rolling score:** the sum of the last (up to) 8 scored weeks divided by 8, so one lucky week counts
  for an eighth and a new miner starts small.
- **Weights:** miners with a positive rolling score share the pool in proportion to it (linear, so a
  lucky long shot is not rewarded more than its share). New miners with complete, on-time forecasts and
  no scored week yet share a probation pool capped at 5%. Whatever no miner earned goes to the owner
  hotkey, and subnet 696 burns it (`RecycleOrBurn` is `Burn`), so unearned weight pays no one.

## How a forecast is sealed

1. The miner encrypts its forecast file with a fresh AES-256-GCM key. The associated data is
   `afriradar-nowcast|netuid|week|hotkey`, and the file itself names the subnet, week and hotkey.
2. Before the cutoff (Friday 23:59 WAT, 22:59 UTC) it commits two records on chain: the file's content
   address in the clear (`nc1 week CID url`), and the file key in a timelocked commitment set to the
   first drand round after the cutoff (`nck1 week CID key`).
3. The chain itself decrypts the key at that round. There is no reveal step for the miner, so nobody can
   read a forecast before the cutoff and no miner can hold one back after it.

## Attacks and defences

| Attack | Defence | Evidence |
|---|---|---|
| Copy a rival's file record before the cutoff | The key is timelocked; the copier never has it: "no key", -1 | `tests/test_loop.py` miner `copycat` |
| Replay a rival's sealed records byte for byte (file record and timelocked key) | The chain reveals the same key for both, but the file is sealed to the rival's hotkey: "cannot open", -1 | `test_loop.py` miner `replayer`; `tests/test_adversary.py`; live, 21 December: on spare channel 201 the chain revealed a copied timelocked record in the same block and with the same text as the original, so the attack is real and the hotkey binding is what stops it; uid 4 on subnet 696 from the week of 25 December |
| Copy a forecast after the reveal | Only a file record in a block before the cutoff counts; a later post is "late" and cannot replace an on-time file | `test_loop.py` miner `late`; `test_late_recommit_cannot_replace_an_on_time_file` |
| Withhold a forecast that looks bad | No miner reveal step; clearing the key before the cutoff scores -1. In the replay, insider-quality data that skips 30% of weeks averages -0.024 a week and earns about a tenth of the weight (0.090 against 0.825) of the same data sent every week (+0.693) | `test_loop.py` miner `withholder`; `data/replay/summary.json` |
| Delay the reveal by timelocking to a later round | The key must name a round within 60 seconds of the first round after the cutoff | `test_loop.py` miner `wrong-round` |
| Post the key in the clear | Only a key the chain revealed from a timelock counts | `test_loop.py` miner `clear-key` |
| Resubmit the last published figures (lazy) | Skill exactly 0, so no weight once its first week is scored | `tests/test_core.py` `test_resubmitting_the_baseline_through_a_file_scores_exactly_zero`; `test_loop.py` miner `lazy`; live: uid 5 on subnet 696 |
| Send older data | Negative skill: -0.287 a week in the replay, no weight | `data/replay/summary.json` (`stale`) |
| Sybil shotgun: many hotkeys with random spreads around the baseline | Noise around the baseline loses on average: five sybils averaged -0.375 to -0.401 and never beat the baseline in 97 weeks. Each hotkey also pays the registration burn and has half of it locked as collateral (`collateral_lock_share` 0.5 on subnet 696) | `data/replay/summary.json` (`sybil-1..5`) |
| Forecast only the easy funds | Every missing target scores -1 | `test_core.py` `test_missing_targets_and_unopenable_files_score_minus_one` |
| Farm the probation pool with fresh hotkeys | Capped at 5% in total, split across all new miners, and it ends at a miner's first scored week (2 to 3 weeks), while each hotkey pays the registration price | `scoring.weights`; `test_core.py` `test_weights` |
| Hostile files or links to stall or crash validators | Every miner is handled on its own; links must be http(s) to public addresses, redirects are checked hop by hop, a download has 20 seconds in total and at most 256 KiB, a forecast at most 64 KiB | `tests/test_hardening.py` (`test_internal_addresses_are_never_contacted`, `test_dripping_body_headers_or_chunk_header_are_cut_off`, `test_hostile_url_cannot_stop_the_validator` and others) |
| Fake the ground truth | The owner's job commits each live week's manifest (hashes of the SEC file, the parser and the label); validators score a live week only when their label archive matches it, and anyone can re-derive a week from SEC's own file with `python -m nowcast verify` | `tests/test_live.py`; `test_hardening.py` publish tests |
| Validators copying each other's weights | Commit-reveal weights are on for subnet 696 (`commit_reveal_weights_enabled`, period 1), so a copier only sees weights a tempo late | subnet hyperparameters, read from chain |

## Validators and Yuma

Scores follow from public data (SEC's file and the commitments on chain) and open code, so honest
validators set the same weights. Subnet 696 runs Yuma 3 (`yuma_version` 3, `kappa` 0.5): a validator
whose weights stray from the stake-weighted consensus is clipped and earns less. A validator's weights
change only when a week's forecasts are opened or a week is scored (or a miner leaves), at most about
twice a week, so bonds build steadily instead of chasing noise.

## Collusion

- **Miners sharing one forecast.** Each colluder must seal the file under its own hotkey, so the group
  is a set of clones of one forecast: see the first limit below.
- **A validator leaking forecasts to a favoured miner.** It has nothing to leak: before the cutoff a
  validator holds only ciphertext, and the key opens for everyone at the same drand round.
- **A validator favouring a miner in its weights.** Scores follow from public data, so every honest
  validator computes the same weights and a favoured weight stands out. Yuma clips weight above the
  stake-weighted consensus, so a minority validator cannot carry it, and its own dividends fall.
- **Validators holding a stake majority.** They could set any weights, as on any subnet. Because every
  input is public, anyone can recompute the weights and show the deviation.
- **The owner and the ground truth.** The owner's job dates each week on chain, and a validator scores a
  week only when its label archive matches the manifest's hashes. A false label would need a false
  archive too, and `python -m nowcast verify` lets anyone re-derive a week from SEC's own file. The
  owner gains nothing by holding scores down, because unearned weight is burned. Before mainnet the
  owner key moves to a multisig.

## No axons

Miners serve nothing. A forecast travels as two on-chain records and a file at a public address, so
validators never call miners: no request timing to game, no miner to flood, and a validator that
missed a run reads the same records on its next one.

## Limits we accept

- **Clones of a good forecast each earn its score.** Weights are linear, so several hotkeys sending the
  same good forecast take a larger share of the pool than one copy would, at the expense of other
  miners. The bound is economic: each hotkey pays the registration price and has half of it locked as
  collateral.
- **Early access to SEC's file wins.** A commitment proves when a forecast was made, not what data it
  used. The subnet pays for information, so a miner who sees the figures early earns for it.
- **Ground truth is slow.** SEC publishes 10 to 12 days late, so a week is scored about two weeks after
  its cutoff and a new miner waits that long for its first score. Probation keeps it forecasting.
- **One source of truth.** Every label comes from SEC Nigeria's weekly report. If SEC skips a week,
  that week is never scored.

## Watching it live

`python -m nowcast status --netuid 696` shows what every miner has sealed for the current week. The
validator's record (each miner's status and score per week) is on the
[`ops` branch](https://github.com/Risingtell/afriradar-nowcast/blob/ops/validator/state.json). Two of
the miners there are adversaries we run ourselves, so the defences can be seen working on chain:

- **uid 4, copycat:** re-posts uid 2's sealed forecast byte for byte. Expected: "cannot open" after each
  reveal, then -1 when the week is scored, and never any weight.
- **uid 5, lazy:** resubmits the last published figures. Expected: probation weight until its first week
  is scored, then a score of exactly 0 and no weight.
