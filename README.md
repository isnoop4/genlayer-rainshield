# RainShield — parametric rain insurance on GenLayer

**One Intelligent Contract. The validators read the weather themselves and
the payout is automatic.**

RainShield is rain-index insurance for smallholder farmers on GenLayer
studionet (chain 61999). A farmer buys a policy for a location, a coverage
window and a rainfall threshold in millimetres, and pays a premium in GEN
into a pool funded by underwriters. After the window ends anyone calls
`settle(policy_id)`:

1. The contract itself fetches the observed daily rainfall for that
   location and window from the public Open-Meteo archive API (no API key)
   with `gl.nondet.web.get`.
2. Every validator re-fetches and re-sums it. They agree when the totals
   are within a tolerance (1 mm or 2 %, whichever is larger) **and** land on
   the same side of the policy threshold.
3. Total rainfall below the threshold means drought: the insured amount is
   sent to the farmer. Otherwise the premium stays in the pool.

No claims adjuster, no dispute court, no off-chain oracle operator, and no
LLM: the outcome is a number from a public source, so the settlement note
stored on-chain is built deterministically from that number.

## Live deployment (studionet, chain 61999)

- **Contract:** `0x7865A29Ed8a6aFe923e29e86930f853F983Ea7f2`
- **Explorer:** https://explorer-studio.genlayer.com/address/0x7865A29Ed8a6aFe923e29e86930f853F983Ea7f2
- **Deployer:** `0xfD7d408f5Cc0A4d507bDc41c48B4A00A8C9Fc399`
- **Deploy tx:** `0x93ecaa7c9e485f87df52561e98a445b7f022f5806b51f984317039abf6564ec2` (premium 1000 bps, settle delay 2 days)
- **Pool deposit, 10 GEN:** `0x215abc9aed8022512352aa3708194d1615f34b4128c6efb833a9e2e3ccc5c494`
- **Policy #1** Yogyakarta, 2026-11-24..26, < 20 mm, 2 GEN: `0x0f9653a6dbb68fb1ae6f920013e4f492305d1d3fa5923ca5dbbd847ffa9c6720`
- **Policy #2** Central Lombok, 2026-12-01..14, < 60 mm, 3 GEN: `0xe5ede5880a9ab78ccf97a289a829d62e7b9947a3d720c6b7ce8e65848658f27b`
- **Policy #3** Kupang, 2026-12-01..31, < 120 mm, 2 GEN: `0x6203eabd6a34a73723fb8f7f72eaca6ba9929e2ef7dd1bbdc99281c8d12777d9`

All FINALIZED. Pool after seeding: capital 10.7 GEN, locked 7 GEN, free
3.7 GEN, premiums collected 0.7 GEN, 3 active policies. Full record in
`deployment.json`.

**Production policies are not settled yet.** Cover must start after the
purchase date, so the first production policy (#1) can only be settled from
2026-11-28 UTC. The settle path itself has been run live on a separate test
instance, with one payout and one no-payout; see "Settle-path test instance"
below.

- **Demo page:** https://isnoop4.github.io/genlayer-rainshield/

## Why GenLayer

A normal chain cannot read a weather API, so parametric insurance there
needs a trusted oracle operator. Here the contract performs the HTTP
request inside consensus, and the equivalence rule is written for real
weather data: re-analysis values can differ slightly between calls, so
validators compare with a tolerance and must agree on the payout outcome,
instead of demanding byte-identical responses.

## Rainfall source

```
https://archive-api.open-meteo.com/v1/archive?latitude=<lat>&longitude=<lon>&start_date=<YYYY-MM-DD>&end_date=<YYYY-MM-DD>&daily=precipitation_sum&timezone=UTC
```

- `<lat>` / `<lon>` are printed with exactly 4 decimals (e.g. `-7.8000`).
- The contract reads `daily.precipitation_sum` (a list, one value in mm
  per UTC day) and requires exactly one non-null value per day of the
  window. Missing or `null` days make `settle` refuse (`NOT_READY`) and the
  policy stays `ACTIVE`.
- Checked with curl on 2026-11-22 (UTC) for `latitude=-7.8000&longitude=110.3600`,
  `2026-10-01..2026-10-07`: HTTP 200,
  `"daily":{"time":[…7 days…],"precipitation_sum":[0.80,1.20,0.70,1.20,1.10,0.60,1.40]}`.
- `rainfall_url(policy_id)` returns the exact URL a policy will settle on.

The most recent days in the archive are provisional and can be revised
later. `settle_delay_days` (constructor argument) sets how long after the
window `settle` is allowed: use `5` for final values, a smaller number for
a quick demo.

## Contract — `contracts/rainshield.py`

Constructor: `RainShield(premium_bps: u256, settle_delay_days: u256)`
— `premium_bps` 1–5000 (1000 = 10 % of the insured amount),
`settle_delay_days` 0–30.

| Method | Kind | What it does |
|---|---|---|
| `deposit() -> u256` | write, payable | Underwriter adds GEN, receives pool shares at the current share price |
| `withdraw(share_amount: u256) -> u256` | write | Burns shares for GEN; refused if it would touch capital locked behind active policies |
| `quote_premium(insured_wei: u256) -> u256` | view | Premium for an insured amount |
| `buy_policy(lat_e4: int, lon_e4: int, start_date: str, end_date: str, threshold_mm: u256, insured_wei: u256) -> u256` | write, payable | Farmer buys a policy; value must equal the premium exactly |
| `settle(policy_id: u256) -> str` | write | Fetches rainfall, validators agree, pays out or keeps the premium. Returns `PAID_OUT` or `NO_PAYOUT` |
| `expire(policy_id: u256) -> u256` | write | 60 days after the window with no settlement: refunds the premium, releases the capital |
| `get_policy(policy_id: u256) -> str` | view | One policy as JSON |
| `list_policies() -> str` | view | All policies as JSON |
| `policy_count() -> u256` | view | Number of policies |
| `rainfall_url(policy_id: u256) -> str` | view | Exact Open-Meteo URL for a policy |
| `pool_state() -> str` | view | Capital, locked, free, shares, premium rate, totals (JSON) |
| `shares_of(underwriter: Address) -> u256` | view | Shares held |
| `share_value(underwriter: Address) -> u256` | view | Current GEN value of those shares (wei) |
| `contract_balance() -> u256` | view | GEN held by the contract |
| `set_premium_bps(new_premium_bps: u256)` | write | Owner only; applies to future policies |

Units: money is GEN in wei. `lat_e4` / `lon_e4` are degrees × 10,000 as
integers (`-7.8` → `-78000`). `threshold_mm` is whole millimetres. Observed
rainfall is stored in hundredths of a millimetre (`observed_mm_x100`).

Rules enforced on purchase:

- latitude −90…90, longitude −180…180, valid `YYYY-MM-DD` dates
- window of 1–92 days that starts **after today (UTC)** — no cover for
  weather that is already known
- threshold 1–5000 mm, premium must be > 0 and paid exactly
- **solvency guard:** the pool's free capital (capital − locked) must cover
  the full insured amount, which is then locked until settlement

Consensus in `settle` (`gl.vm.run_nondet_unsafe`): the leader returns
`{status, total_x100, days}`. A validator re-runs the fetch and accepts
only if the status matches and, for `OK`, both totals are on the same side
of the threshold and differ by at most `max(1.00 mm, 2 % of the leader's
total)`.

## Tests and lint

```
genvm-lint check contracts/rainshield.py
python -m pytest tests/ -v
```

13 direct-mode tests (web mocked, clock warped): pool deposit, policy
purchase and locking, input validation, solvency guard on sale and on
withdraw, drought payout, wet-season no payout, too-early settlement,
incomplete or unreachable data, validator tolerance (accepts +0.6 mm,
rejects +20 mm, rejects a different outcome, rejects an unreachable API,
rejects totals 0.1 mm apart on opposite sides of the threshold), expiry
refund, admin and constructor guards.

## Settle-path test instance

The production contract above cannot settle a policy until its window has
ended, so to exercise `settle` end to end without waiting, a **separate test
instance** was deployed. It is not the production contract and holds no
production policies.

- Source: `contracts/rainshield_testclock.py` (`RainShieldTestClock`). It is
  `contracts/rainshield.py` plus one thing: an owner-set `clock_offset_days`
  that moves the contract's date back. Nothing else differs: same rainfall
  URL, same validator comparison, same payout logic.
- Address: [`0xf144e2C2ab7537727c3Ea039654E8D070ce2FC71`](https://explorer-studio.genlayer.com/address/0xf144e2C2ab7537727c3Ea039654E8D070ce2FC71)
- What was moved: only the date, and only so two policies could be bought for
  windows that are already in the past. The clock was then restored to the
  real date (offset 0) before settling. The rainfall is real Open-Meteo
  archive data, fetched by the leader and re-fetched by every validator.
- Script: `deploy/testclock.mjs`. Full output: `testclock-results.json`.

Run on 2026-11-27, every transaction FINALIZED with MAJORITY_AGREE:

| Step | Result | Transaction |
| --- | --- | --- |
| Deploy (premium 10 %, settle delay 2 d, clock offset 60 d) | deployed | `0x3339c3c64d637453bb9e62d791be3ed40f6dfc8956e9ad225ffdf4eecbad7e94` |
| Deposit 10 GEN | pool funded | `0x2c4c187db7ce71c72709cf156e43266afd1f1ad33dde8bcd5396745dba3f5f27` |
| Buy policy #1, Kupang (NTT), 2026-10-05..18, < 30 mm, 2 GEN | ACTIVE | `0x52cf4f72e45dbf5a847e1de272ebe8f5a84cf06e4ec0a7f9a59241c5ee436fc3` |
| Buy policy #2, Bogor, 2026-11-01..14, < 30 mm, 2 GEN | ACTIVE | `0x5e5ea1016e7ccdd5c429701a58d20224e394cfdd13e65f537b190f131fad4202` |
| Restore clock (offset 0) | real date | `0xe16f4f01df8d5a0b6d9ca3e63dc39167b83c137ca0d291256fb2883c8d61f3a3` |
| Settle #1 | **PAID_OUT**: 14.90 mm observed, below 30 mm, 2 GEN sent to the farmer | `0x9100241c8919b8bd7d99c6fcfc37c5ae16e0a4291a787d58c79a6cf1c2bf5253` |
| Settle #2 | **NO_PAYOUT**: 47.30 mm observed, premium stays in the pool | `0x4ef32ae9b72cefefc08edbc188c780767865e50418fe15d64d89ad615dcf0b97` |

Pool after the run: 8.4 GEN capital, 0 locked, 0.4 GEN premiums collected,
2 GEN paid out.

Limits of this test: a clock that the owner can move would be unacceptable in
production, which is why it exists only in the test file. It shows that the
settle logic and validator agreement work on live data; it is not a
settlement of a production policy.

## Deploy and seed

`genlayer-js` 2.x is the only dependency (`package.json`). Install it yourself
before running the scripts; nothing in this repo installs anything. Studionet
charges protocol fees, so the scripts estimate a fee deposit for every deploy
and write and send it with the transaction; unused budget is refunded at
finalization. `node deploy/interact.mjs state` is read-only and needs no key.

```
PRIVATE_KEY=0x<testnet key> node deploy/deploy.mjs
CONTRACT=0x… PRIVATE_KEY=0x<testnet key> node deploy/interact.mjs seed
CONTRACT=0x… PRIVATE_KEY=0x<testnet key> POLICY_ID=1 node deploy/interact.mjs settle
CONTRACT=0x… PRIVATE_KEY=0x<testnet key> node deploy/interact.mjs state
```

- `deploy.mjs` — optional `PREMIUM_BPS` (default 1000) and
  `SETTLE_DELAY_DAYS` (default 2). Writes `deployment.json`.
- `interact.mjs seed` — deposits `DEPOSIT_GEN` (default 10) and buys the
  policies in `data/policies.json` whose window starts after today.
- `interact.mjs buy` — one policy from env `LAT_E4 LON_E4 START END
  THRESHOLD_MM INSURED_GEN`.
- The private key is read from the environment only and is never printed
  or written to disk. Use a testnet-only key.

Because cover must start after today, the first settlement can happen at
the earliest `settle_delay_days` after the first demo window ends. With
the defaults and the 3-day demo policy that is a few days after deployment.

## Demo page

`docs/index.html` is a read-only page for GitHub Pages. On every load it
reads `pool_state` and `list_policies` from the production contract and from
the settle-path test instance (genlayer-js 2.2.0 pinned from esm.sh, a
throwaway in-memory account, no wallet), so the pool figures and each
policy's status and observed rainfall come from the chain. If the RPC cannot
be reached it says so and shows the values recorded in its `DEPLOYMENT`
object instead. It also explains the flow and has a settlement simulator
that fetches the same Open-Meteo URL in the browser and applies the same
rule. The page never sends a transaction.

## Known limits

- One data source (Open-Meteo archive, ERA5-based re-analysis on a grid of
  several kilometres). It is not a rain gauge on the farm; basis risk is
  real.
- The premium is a flat rate set by the owner, not priced per location or
  season.
- The clock is the transaction datetime (`gl.message_raw["datetime"]`),
  compared at day granularity in UTC.
- Studionet only; not audited. Do not use with real funds.
