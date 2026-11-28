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

- **v2 test instance (complete):** `0xAda294e2487529196913Aa725Fb18E1B4A65d0A0`
  (https://explorer-studio.genlayer.com/address/0xAda294e2487529196913Aa725Fb18E1B4A65d0A0). Every step below is finalized.
- **v2 production contract (seeded, live):**
  `0x221e76926c7629709a25a57160dc95fbFbEadE70` (https://explorer-studio.genlayer.com/address/0x221e76926c7629709a25a57160dc95fbFbEadE70), deploy tx
  `0x2f6a46779ec89dc07e78044bb91e0e6b32f08da5280e26d3a762452ca837a039`, settle delay 2 days. Three approved products
  (Yogyakarta rice, Central Lombok maize, Kupang (NTT) dryland), 10 GEN pool capital, 3 policies ACTIVE with windows from
  2026-12-01 (0.70 GEN premiums collected, 7 GEN locked). A one-day policy with a 5,000 mm threshold was rejected on this
  contract, tx `0xd1078a7ca8abd0632c928eb2803b7e4343cceaa78e19f1835725629b478d3444`. Full record: `deployment.json`.
- **Previous version (superseded, left untouched):** production
  `0x7865A29Ed8a6aFe923e29e86930f853F983Ea7f2` and its test instance
  `0xf144e2C2ab7537727c3Ea039654E8D070ce2FC71`. The old production contract
  still holds its 10 GEN pool and three unsettled policies. Its source,
  scripts and results are kept in `previous/`.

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
(-6.60, 106.80; 7 to 31 days; at most 6 mm per day; premium 12 %).

| Case | Result on-chain | Independent Open-Meteo read |
|---|---|---|
| One-day policy, 5,000 mm threshold (product #1) | Rejected: transaction finalized with a contract error, no policy created | not applicable |
| Settle policy #4 (Bogor, 2026-11-10 to 2026-11-16) with the contract's date on 2026-11-16, settle delay 0 | Rejected: transaction finalized with a contract error, policy stayed ACTIVE | not applicable |
| Policy #1 (Kupang, 2026-08-01 to 2026-08-14, under 20 mm), closed with `expire` more than 60 days after its window | PAID_OUT, observed 0.30 mm, 2 GEN paid to the farmer, premium not refunded | 0.3 mm |
| Policy #2 (Kupang, 2026-10-05 to 2026-10-18, under 30 mm), `settle` | PAID_OUT, observed 14.90 mm, 2 GEN paid | 14.9 mm |
| Policy #3 (Bogor, 2026-11-01 to 2026-11-14, under 30 mm), `settle` | NO_PAYOUT, observed 47.30 mm | 47.3 mm |
| Policy #4 (Bogor, 2026-11-10 to 2026-11-16, under 30 mm), `settle` after the window finished | NO_PAYOUT, observed 39.10 mm | 39.1 mm |

Pool after the run: capital 6.76 GEN, locked 0, premiums collected 0.76 GEN,
paid out 4 GEN. Full record: `testclock-results.json`.

| Step | Transaction | Status |
|---|---|---|
| deploy TEST INSTANCE (settle delay 0 d, clock offset 150 d) | `0x0ae3286ac7a2c1eeef332c71193b11b47a1a8946b26f4cad0c07086409b7092b` | FINALIZED / FINISHED_WITH_RETURN |
| add_product #1 Kupang (NTT) dryland (7-31 d, <= 3 mm/day, premium 10 %, cap 10 GEN) | `0x27065da70a52ab0b224a981cc7cfaf56e6a8a3e217b639bfc8cd205c674bca71` | FINALIZED / FINISHED_WITH_RETURN |
| add_product #2 Bogor (7-31 d, <= 6 mm/day, premium 12 %, cap 10 GEN) | `0x2c25d4088a82701cde95455107a6e7e083aab2d672546e33d7fa260b246a1fc7` | FINALIZED / FINISHED_WITH_RETURN |
| deposit 10 GEN | `0x95b8950f37abaf1a374e20d4adfc704aa8a3becba01ce1111dd148a552156e1e` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #1 Kupang 2026-08-01..2026-08-14, < 20 mm, 2 GEN (will be past the 60-day grace period) | `0x56131c4287147fb423073950f1e848627a23e48e0585db37db438ef496ce8d6f` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #2 Kupang 2026-10-05..2026-10-18, < 30 mm, 2 GEN | `0x4b110e6431893bddb4d6ac19a2b823d738879685f838b44a4d799130e1d142c5` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #3 Bogor 2026-11-01..2026-11-14, < 30 mm, 2 GEN | `0xae3864874090f6dadc11c63768fa0c9b5a74c7e1a1a7277b0b5625c66089d7ae` | FINALIZED / FINISHED_WITH_RETURN |
| buy_policy #4 Bogor 2026-11-10..2026-11-16, < 30 mm, 1 GEN | `0x0abd4a134d9ff1f8e35da41863644a035bce183d37b60f7a741c5e80692fd053` | FINALIZED / FINISHED_WITH_RETURN |
| REJECTED: one-day policy with a 5,000 mm threshold (product #1, 2026-08-01..2026-08-01) | `0x924af1751b07971f3a19d5e5ca50c79bc50dd26e96f112448f2c49ab4aab6030` | FINALIZED / FINISHED_WITH_ERROR |
| set_clock_offset_days (contract date = 2026-11-16, final covered day of policy #4) | `0x9a72df6fc112174f1f6da46ab977ead3ab802411c8ba902db9f015bae02f383f` | FINALIZED / FINISHED_WITH_RETURN |
| REJECTED: settle #4 on its final covered day (settle delay 0) | `0x43186bbe9bc0de3aaba656861da3d11c5668aa5375ff601b1818e106500c7720` | FINALIZED / FINISHED_WITH_ERROR |
| set_clock_offset_days 0 (clock restored to the real date) | `0x112e7e206e8490d290ec971fdc0ad2b8b55924d40d356b4245c146ea2022c3a2` | FINALIZED / FINISHED_WITH_RETURN |
| expire #1 (more than 60 days after its window; valid data, payable) | `0x1704608b0ae6859d4ce42b172e2db065ffaed358ea55754ac54774c607ac405a` | FINALIZED / FINISHED_WITH_RETURN |
| settle #2 | `0x77653957bd0eab189da407549dcfba897c2b6a298b022f6bbf0b02c9df482fbc` | FINALIZED / FINISHED_WITH_RETURN |
| settle #3 | `0x29dcbcd475aded617950447a9783d829ca3f6db6749addbad27f7459c3d25ca4` | FINALIZED / FINISHED_WITH_RETURN |
| settle #4 (after its window finished) | `0x599f2789a99d69eb11dc52ff9c4d67a7234a7f11177bace4c08f3c95ff6273b9` | FINALIZED / FINISHED_WITH_RETURN |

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
