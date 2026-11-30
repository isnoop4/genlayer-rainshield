# RainShield — parametric rain insurance on GenLayer

**One Intelligent Contract. The validators read the weather themselves and
the payout is automatic.**

RainShield is rain-index insurance for smallholder farmers on GenLayer
studionet (chain 61999). Underwriters fund one shared pool. Cover is sold
only inside **coverage products approved by the pool owner**. A farmer
picks a product, a coverage window and a rainfall threshold inside that
product's limits and pays the product's premium in GEN. Once the whole
window has finished anyone calls `settle(policy_id)`:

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

## What changed in version 2

| Risk in version 1 | Rule in version 2 |
|---|---|
| Any buyer could choose any threshold up to 5,000 mm on any window at one flat premium, so a near-certain payout could be bought. | Policies exist only inside owner-approved products. A product fixes the location, the window length (never under 7 days), a threshold cap in mm per covered day (never above 10), its own premium (1 % to 50 %) and an exposure cap. `buy_policy` refuses anything outside those limits. A one-day policy with a 5,000 mm threshold is rejected, and the owner cannot register a product that would allow one. |
| `settle` was allowed on the final covered day when the settle delay was 0. | `settle` is refused until the day after the final covered day plus the settle delay. This holds with a delay of 0. |
| `expire` refunded the premium 60 days after the window without looking at the rainfall, which could cancel a payable claim. | `expire` first reads the rainfall with the same validator consensus as `settle`. With valid data the policy is closed normally and a drought is paid in full. The premium is refunded only when no valid data is available. |

## Status of the live deployment (studionet, chain 61999)

Deployer of every contract below: `0xfD7d408f5Cc0A4d507bDc41c48B4A00A8C9Fc399`.

- **v2 test instance (complete):** `0x921f6b6A173fE473B9bc1e6cAAB5dfF23B403f0C`
  (https://explorer-studio.genlayer.com/address/0x921f6b6A173fE473B9bc1e6cAAB5dfF23B403f0C). Every step below is finalized, and both payouts were
  checked against the farmer's balance.
- **v2 production contract (seeded, live):**
  `0xBAB747630D5745b747A398C4A48d6c73eE71AD0b` (https://explorer-studio.genlayer.com/address/0xBAB747630D5745b747A398C4A48d6c73eE71AD0b), deploy tx
  `0xeb2930ff83d361d0d9ccd8b662c2c8a4314c123fbdd0464972e1030ac2f487b2`, settle delay 2 days. Three approved products
  (Yogyakarta rice, Central Lombok maize, Kupang (NTT) dryland), 10 GEN pool capital, 3 policies ACTIVE
  (0.7 GEN premiums collected, 7 GEN locked):
  #1 Yogyakarta rice 2026-12-01 to 2026-12-14, under 60 mm, 2 GEN insured;
  #2 Central Lombok maize 2026-12-01 to 2026-12-14, under 60 mm, 3 GEN insured;
  #3 Kupang (NTT) dryland 2026-12-01 to 2026-12-31, under 120 mm, 2 GEN insured;
  a one-day policy with a 5,000 mm threshold was rejected on this
  contract, tx `0x520f21c439be947291e2446033faa28f696953170de8bb99481ccef866b5a9d1`. Full record: `deployment.json`.
- **Superseded v2 instances (payouts never arrived):** production
  `0x221e76926c7629709a25a57160dc95fbFbEadE70` and test instance
  `0xAda294e2487529196913Aa725Fb18E1B4A65d0A0`. Both paid with
  `gl.get_contract_at(addr).emit_transfer(...)`, an internal contract-to-contract
  message that an ordinary account cannot receive. The transactions finalized and
  the policies were recorded as PAID_OUT, but the GEN stayed in the contract: the
  old test instance holds 10.76 GEN while its books say 6.76 (two recorded payouts
  of 2 GEN never left), and the old production contract (10.7 GEN, three ACTIVE
  policies) could not have paid a claim. They are left untouched; their records
  are `previous/deployment-v2-unpaid.json` and
  `previous/testclock-results-v2-unpaid.json`. The contract now pays through an
  external message (`@gl.evm.contract_interface`) and the tests fail on any
  internal payout message.
- **Version 1 (superseded, left untouched):** production
  `0x7865A29Ed8a6aFe923e29e86930f853F983Ea7f2` and its test instance
  `0xf144e2C2ab7537727c3Ea039654E8D070ce2FC71`, which has the same payout fault
  (holds 10.4 GEN, books say 8.4: a recorded 2 GEN payout never left). The old
  production contract still holds its 10 GEN pool and three unsettled policies.
  Source, scripts and results are kept in `previous/`.

## Test instance: the three review cases on real rainfall

The test instance is `contracts/rainshield_testclock.py`, generated from the
production contract by `tools/make_testclock.py`. It differs in one thing:
an owner-set clock offset. It is a **test instance, not the production
contract**. The clock was moved back only to buy policies for windows that
are already in the past and to put the contract's date on a final covered
day. It was restored to offset 0 before any policy was closed. Rainfall is
real Open-Meteo archive data fetched by every validator.

Deployed with settle delay 0 and two products: Kupang (NTT) dryland
(-10.18, 123.61; 7 to 31 days; at most 3 mm per day; premium 10 %) and Bogor
(-6.60, 106.80; 7 to 31 days; at most 6 mm per day; premium 12 %). The four
policies were bought by a throwaway farmer account, `0xd3ddcaEC8e9c05210460E1ea13b3A57d15A0346F`;
`expire` and `settle` were sent by the owner, so the farmer did not send the
paying transaction.

| Case | Result on-chain |
|---|---|
| One-day policy, 5,000 mm threshold (product #1) | Rejected: transaction finalized with a contract error, no policy created |
| Settle policy #4 (Bogor, 2026-11-10 to 2026-11-16) with the contract's date on 2026-11-16, settle delay 0 | Rejected: transaction finalized with a contract error, policy stayed ACTIVE |
| Policy #1 (Kupang, 2026-08-01 to 2026-08-14, under 20 mm), closed with `expire` more than 60 days after its window | PAID_OUT, observed 0.30 mm, 2 GEN paid to the farmer, premium not refunded |
| Policy #2 (Kupang, 2026-10-05 to 2026-10-18, under 30 mm), `settle` | PAID_OUT, observed 14.90 mm, 2 GEN paid |
| Policy #3 (Bogor, 2026-11-01 to 2026-11-14, under 30 mm), `settle` | NO_PAYOUT, observed 47.30 mm |
| Policy #4 (Bogor, 2026-11-10 to 2026-11-16, under 30 mm), `settle` after the window finished | NO_PAYOUT, observed 39.10 mm |

An independent read of the Open-Meteo archive for the same four windows gave
0.3, 14.9, 47.3 and 39.1 mm.

A payout is counted only when the GEN arrived. The script reads both balances
from the chain before and after and stops unless the contract fell by exactly
the amount and the farmer rose by exactly the amount:

| Payout | Amount | Farmer before → after | Contract before → after |
|---|---|---|---|
| expire #1 | 2 GEN | 9.239685 → 11.239685 | 10.76 → 8.76 |
| settle #2 | 2 GEN | 11.239685 → 13.239685 | 8.76 → 6.76 |

Pool after the run: capital 6.76 GEN, locked 0, premiums collected 0.76 GEN,
paid out 4 GEN; the contract's balance equals the capital. Full record:
`testclock-results.json`.

| Step | Transaction | Status |
|---|---|---|
| deploy TEST INSTANCE (settle delay 0 d, clock offset 150 d) | `0x495a0f3f960bf895d4457eda80786e811907f6cc73977494f6d855eb99de1cef` | FINALIZED / FINISHED_WITH_RETURN |
| add_product #1 Kupang (NTT) dryland (7-31 d, <= 3 mm/day, premium 10 %, cap 10 GEN) | `0xe05da92cda9ee67c9b7215679a66bee18864b75d32c484ffd2846859d8132de7` | FINALIZED / FINISHED_WITH_RETURN |
| add_product #2 Bogor (7-31 d, <= 6 mm/day, premium 12 %, cap 10 GEN) | `0x2e2cea9c45de4fb24f9edea9c5026ff152b3ff04a79cc2008c1fcedd43a17836` | FINALIZED / FINISHED_WITH_RETURN |
| deposit 10 GEN | `0x2186777168f3d9a4267d6ebf630437a268bf27b817d8fea1414adff618fe2849` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #1 Kupang 2026-08-01..2026-08-14, < 20 mm, 2 GEN (will be past the 60-day grace period) | `0xf3be301031447fcfa009272644621e10c08c7e8dc0a8b4fcd9bc76704b13976e` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #2 Kupang 2026-10-05..2026-10-18, < 30 mm, 2 GEN | `0x1ebf6e0ff152f15f6357d03f80fdb865d21bc2a7774325b9d68ac18ecfe76384` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #3 Bogor 2026-11-01..2026-11-14, < 30 mm, 2 GEN | `0xaa0eb2869873cfb86c6d4d2d9a8501c833599b8ef6823ea93eaf39ce34d35bc0` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #4 Bogor 2026-11-10..2026-11-16, < 30 mm, 1 GEN | `0x28d9aa478195eace558a3f4f0b4f84672cb88e2ba959f693e1bbc53beecbf138` | FINALIZED / FINISHED_WITH_RETURN |
| REJECTED: one-day policy with a 5,000 mm threshold (product #1, 2026-08-01..2026-08-01) | `0x67a75b5abcb6e8dead86385e7406bbb1f9cb9826a8846cc10956daf51a0321dc` | FINALIZED / FINISHED_WITH_ERROR |
| set_clock_offset_days (contract date = 2026-11-16, final covered day of policy #4) | `0x2a368dd762102c786a398c54bd2cd925a8012619a0ab869542904b5b86f03b58` | FINALIZED / FINISHED_WITH_RETURN |
| REJECTED: settle #4 on its final covered day (settle delay 0) | `0xf645e44adeb9fef1ec718729b25f8cab998dfbaca17f71b1e46697550819ba86` | FINALIZED / FINISHED_WITH_ERROR |
| set_clock_offset_days 0 (clock restored to the real date) | `0xe794b9a1551e320d6411f3462a5315acb24236643f360dc20ef540b3a01f727f` | FINALIZED / FINISHED_WITH_RETURN |
| expire #1 (more than 60 days after its window; valid data, payable) | `0xf96746475a511f4cbe91af5edd0c21cacb7f0525dd7400911c3f60efba7346fd` | FINALIZED / FINISHED_WITH_RETURN |
| settle #2 | `0x192293458ad56fb186fd6f1baa60882bb1f36ffdf34b7c8395e2a597ca243c94` | FINALIZED / FINISHED_WITH_RETURN |
| settle #3 | `0x4e2b2349d34d8905aa083d3fba9d075e60d76816f3cceecff82ed8f5f5363090` | FINALIZED / FINISHED_WITH_RETURN |
| settle #4 (after its window finished) | `0xf4ca2e483f3170d15af3b682d09cf18200160468f43754a68c3362a39bd5e3b4` | FINALIZED / FINISHED_WITH_RETURN |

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

Constructor: `RainShield(settle_delay_days)`. The deployer is the pool owner.

| Method | Who | What |
|---|---|---|
| `add_product(name, lat_e4, lon_e4, min_days, max_days, max_mm_per_day, premium_bps, max_exposure_wei)` | owner | Approve one coverage configuration. |
| `set_product_active(product_id, active)` | owner | Open or close a product for new policies. |
| `deposit()` payable / `withdraw(share_amount)` | underwriters | Share-based pool. Only free capital can be withdrawn. |
| `buy_policy(product_id, start_date, end_date, threshold_mm, insured_wei)` payable | farmer | Must fit the product, start after today, pay the exact premium, and fit the pool's free capital and the product's exposure cap. |
| `settle(policy_id)` | anyone | From the day after the final covered day plus the settle delay. |
| `expire(policy_id)` | anyone | More than 60 days after the window. Reads rainfall first; refunds only without valid data. |
| views | anyone | `list_products`, `get_product`, `max_threshold_mm`, `quote_premium`, `list_policies`, `get_policy`, `rainfall_url`, `pool_state`, `shares_of`, `share_value`, `contract_balance`, `policy_count` |

Units: GEN in wei, coordinates in degrees x 10,000, thresholds in whole
millimetres, observed rainfall in hundredths of a millimetre.

## Tests and lint

```
genvm-lint check contracts/rainshield.py
genvm-lint check contracts/rainshield_testclock.py
python -m pytest tests/ -v
```

24 direct-mode tests (web calls mocked, no network). The three review cases
have their own tests:

- `test_steward_one_day_5000mm_policy_is_rejected`
- `test_steward_final_day_settlement_is_rejected` (and
  `test_steward_final_day_plus_delay_is_rejected`)
- `test_steward_payable_policy_after_grace_period_is_paid_not_refunded`

Product rules are covered by `test_only_owner_approves_products`,
`test_product_parameter_guards`, `test_product_window_and_premium_rules`,
`test_product_exposure_cap_and_release` and
`test_closed_product_sells_nothing_new`.

## Deploy and run

Dependency: `genlayer-js` 2.2.0 (studionet charges protocol fees, every
write carries a fee estimate). The key is read from the `PRIVATE_KEY`
environment variable only; use a testnet-only key.

```
MODE=test node deploy/v2.mjs         # test instance: deploy and run all cases
MODE=production node deploy/v2.mjs   # production: deploy, products, pool, policies
node deploy/state.mjs [0x<contract>] # read-only state, no key
```

`deploy/v2.mjs` records each transaction hash as soon as it is known and
never sends a recorded step twice. On a re-run it first confirms any step
whose outcome was not recorded.

## Demo page

`docs/index.html` reads pool, products and policies from the production
contract and the test instance on every load (read-only, no wallet). If the
RPC does not answer it shows recorded values and says so.

## Known limits

- Product limits and premiums are set by the pool owner's judgement. They
  are not derived from a climate model, and nothing on-chain checks that a
  premium matches the real drought probability for that location.
- The owner is a single address with no timelock. It can add or close
  products; it cannot change a policy already sold.
- `expire` refunds when every validator sees no valid data at that moment.
  A temporary outage of the archive at that time would lead to a refund
  even though data exists. `settle` can be called at any time before that.
- One data source (Open-Meteo archive). Archive values can be revised.
- Location is matched to the product exactly; the archive grid cell is a
  few kilometres wide.
- Not exercised live: the refund branch of `expire` (no valid data), the
  exposure cap, closing a product, `withdraw`, a validator disagreeing with
  the leader.
- The test instance's clock offset exists only in the test contract.
