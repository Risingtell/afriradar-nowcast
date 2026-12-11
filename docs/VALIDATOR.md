# Run a validator on subnet 696 (Bittensor testnet)

About ten minutes of setup, then it runs by itself. You need Linux, macOS or WSL, Python 3.10 or newer,
and any machine that is online most of the day. No GPU and no real TAO.

## 1. Install

```
git clone https://github.com/Risingtell/afriradar-nowcast
cd afriradar-nowcast
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[chain]"
```

## 2. Make a test wallet

```
btcli -w nowcast -H default wallet create
```

Write down the words it prints. Copy the coldkey address, then claim 1 test TAO for it at
https://taoswap.org/testnet-faucet (test TAO has no value).

## 3. Register

```
btcli --network test subnets burn-cost 696
btcli --network test -w nowcast -H default subnets register --netuid 696
```

The price is normally about 0.0005 test TAO. It rises for a while after each registration and then falls back.

## 4. Run it

```
while true; do
  git pull -q
  python -m nowcast validate --netuid 696 --wallet nowcast
  sleep 3600
done
```

Keep it going in `tmux` or `screen`. `git pull` brings in new SEC weeks; your validator only trusts a week
when its hashes match the owner's fingerprint on chain, and `python -m nowcast verify` re-derives the
latest week from SEC's own file.

Weights are signed by the hotkey, so the loop never asks for your coldkey password.

## What a healthy run prints

```
{"collected": ["2026-11-20", "2026-11-27", "2026-12-04", "2026-12-11"], "scored": [], "errors": [], "weights": {"0": 1.0}, ...}
```

- `errors` is empty.
- `weights` gives everything to uid 0 (burned) until a miner has a forecast that opened or a scored week.
- "Weights ... were last set N blocks ago" means two runs were under 20 minutes apart. The next one works.

Something else? Open an issue: https://github.com/Risingtell/afriradar-nowcast/issues
