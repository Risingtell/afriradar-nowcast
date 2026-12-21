# Go-to-market

## 1. The commodity and who buys it

- **Commodity:** a weekly nowcast of every Nigerian money market fund's size and week-to-date yield,
  sealed on chain at the Friday cutoff and scored against SEC Nigeria's own report when it lands 10 to
  12 days later. The market today: 53 funds holding 7.3 trillion naira in 973,572 unitholder accounts
  (SEC's report for the week of 11 December 2026).
- **Ideal customer:** the strategy or sales desk of a Nigerian fund manager that tracks competitors'
  flows. The budget owner is the head of strategy or the chief investment officer. The tool they use
  today is SEC's spreadsheet, which describes a week that ended almost two weeks earlier.
- **First three customers, by type:**
  1. **Fund managers** (about 50 run the 53 money market funds): who gained and lost money this week,
     two weeks before SEC says so. Size is where simple models already beat SEC's last figures (the
     backtest in our proposal).
  2. **Fintech savings apps** that rank money market funds for their savers by yield.
  3. **Developers and AI agents** that buy fund data per request through AfriRadar's API, paid in USDC
     over x402 (`npm install afriradar`: SDK, CLI and MCP server).
- **Job to be done:** know where the money market stands this week, not where it stood two weeks ago.

## 2. Why a subnet

- **The answer is checkable.** SEC publishes every fund's true figures on a fixed lag, so every forecast
  is scored objectively against the regulator's own file. That is the shape Yuma consensus needs.
- **The information is scattered.** Flows show up in managers' own disclosures, app rankings, daily
  prices and the news. A company would have to hire for each source; the subnet pays whoever brings the
  information, wherever they are.
- **The track record cannot be edited.** Each forecast is sealed on chain before the truth exists, so a
  buyer can audit every week of it.

## 3. Against the alternatives

| | AfriRadar Nowcast | SEC's weekly file | Managers' own pages | Global data terminals |
|---|---|---|---|---|
| Price | From 75,000 naira a month (manager licence); per-request API | Free | Free | Terminal prices |
| Timing | At the Friday cutoff, about two weeks before SEC | 10 to 12 days after the week | Varies by manager | Not built for early Nigerian fund-level estimates |
| Coverage | Every money market fund on one basis | Every fund, raw spreadsheet | One manager's funds, often yields only | Broad markets |
| Verifiability | Sealed before the truth, scored against SEC every week | Official | Self-reported | Vendor's own |

## 4. Revenue beyond emissions

AfriRadar, the team's existing data business (www.afriradar.com), distributes the nowcast and sells it.
Prices from the proposal, at about 1,500 naira to the dollar:

| Customer | Price | Year one | Path to $100k a year |
|---|---|---|---|
| Fund manager licence | 75,000 naira a month (about $50) | 10 = $6,000 | 50 = $30,000 |
| Fintech app feed | 2.5 million naira a year (about $1,670) | 3 = $5,000 | 3 = $5,000 |
| API users | about $20 a month | 0 | 200 = $48,000 |
| Enterprise | from 1.5 million naira a month (about $1,000) | 0 | 2 = $24,000 |
| **Total** | | **about $11,000** | **about $107,000** |

- **Back to the subnet:** part of net revenue buys the subnet's alpha on the open market, so miners earn
  from real customers and not only from emissions.
- **Cost to serve:** SEC's data is free. The testnet subnet runs today on GitHub's free runners and
  Cloudflare's free tier. On mainnet we expect running costs under $1,000 a year, so one or two
  manager licences cover them.
- **Compliance:** data, not advice; no personal recommendations; legal review before the paid launch.

## 5. Channels

- **Direct pilot:** a free 8-week pilot for fund managers and fintech apps in the first quarter of 2027,
  then paid licences at founding prices.
- **AfriRadar:** its fund pages and weekly yields email now, and a nowcast page on www.afriradar.com.
- **Developers and AI agents:** the AfriRadar API and its npm package, paid per request in USDC.
- **A public scorecard:** each scored week, the nowcast beside SEC's figures, so accuracy is in public.

## 6. Miner supply

- **Cheap to join:** a forecast is a small file and two on-chain records. The reference miner runs on a
  free GitHub runner; no GPU.
- **Information pays:** in the 97-week replay, a miner with better information took 82.5% of the
  weight and the open reference model 5.1%. Miners who gather flow data, managers' disclosures or daily
  prices earn the most.
- **Room to grow:** SEC's report covers 226 funds in 9 categories, so the money market's 53 funds are
  the first target set. Beyond Nigeria, AfriRadar already sells Kenya's quarterly fund data from the
  Capital Markets Authority, ground truth for a slower, quarterly nowcast.

## 7. Road to mainnet

| When | Milestone |
|---|---|
| 13 January 2027 | Hackathon submission; subnet 696 live on testnet with an owner, a validator, a reference miner and two test adversaries |
| January to March 2027 | Free pilot with fund managers and fintech apps; nowcast page on www.afriradar.com; outside validators on testnet |
| April to June 2027 | Legal review; paid launch; more SEC fund categories; owner key moved to a multisig; security review; mainnet registration (364 TAO on 21 December 2026, about $61,000 at the chain's price feed): the ask is Bitstarter incubation |
| July to September 2027 | Paying customers; revenue buys alpha; a quarterly nowcast for Kenya |

## 8. Risks

| Risk | Mitigation |
|---|---|
| The yield baseline is hard to beat | Size carries 60% of the score; yield stays the hard target, and every replay is published |
| SEC delays or skips a week | That week is never scored, so nothing is paid on a guess |
| Few miners at launch | The reference model is open, so anyone can start from it; probation pays new miners while their first week waits for SEC |
| A buyer mistakes the nowcast for the official figure | It is labelled an estimate and checked against SEC every week |
