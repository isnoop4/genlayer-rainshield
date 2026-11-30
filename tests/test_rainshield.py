"""Direct-mode tests for RainShield v2 (no server, no network).

Run:  <venv>/bin/python -m pytest tests/test_rainshield.py -v
Web calls are mocked by gltest's VMContext; time is set with vm.warp().

gltest quirk (same as Gen402): deploy AND exercise the contract inside ONE
`with vm.activate():` block per test.
"""
import json
import sys
from pathlib import Path

import pytest
from gltest.direct import VMContext, deploy_contract, create_test_addresses

CONTRACT = Path(__file__).resolve().parent.parent / "contracts" / "rainshield.py"
ONE_GEN = 10 ** 18
PREMIUM_BPS = 1000       # 10 %
SETTLE_DELAY = 5
LAT, LON = -78000, 1103600           # Yogyakarta, -7.8000 / 110.3600
START, END = "2026-12-01", "2026-12-07"
BUY_DAY = "2026-11-23T02:00:00Z"
SETTLE_DAY = "2026-12-13T02:00:00Z"   # END + delay + 1: first allowed day


def _body(values):
    days = ["2026-12-%02d" % (i + 1) for i in range(len(values))]
    return json.dumps({
        "latitude": -7.768014, "longitude": 110.39183,
        "daily_units": {"time": "iso8601", "precipitation_sum": "mm"},
        "daily": {"time": days, "precipitation_sum": values},
    })


DRY = [0.80, 1.20, 0.70, 1.20, 1.10, 0.60, 1.40]        # 7.00 mm
WET = [12.70, 4.00, 2.00, 8.40, 10.90, 17.30, 16.20]    # 71.50 mm


def _warp(vm, timestamp):
    """Move the transaction clock. vm.warp() patches datetime.now() but does
    not refresh the SDK's cached gl.message_raw["datetime"], which is the
    field the contract reads, so update both."""
    vm.warp(timestamp)
    gl_mod = sys.modules.get("genlayer.gl")
    if gl_mod is not None and getattr(gl_mod, "message_raw", None) is not None:
        gl_mod.message_raw["datetime"] = timestamp


@pytest.fixture()
def env():
    vm = VMContext()
    # Farmers and underwriters are accounts: a payout must be an external
    # message (EthSend), never an internal one (PostMessage), which an
    # account cannot receive.
    vm.external_sends = []

    def _hook(_vm, request):
        assert "PostMessage" not in request, "an account cannot receive an internal message"
        if "EthSend" in request:
            message = request["EthSend"]
            vm.external_sends.append(int(message["value"]))
        return None

    vm._gl_call_hook = _hook
    owner, underwriter, farmer, other = create_test_addresses(4)
    return vm, owner, underwriter, farmer, other


def _add_product(contract, vm, owner, name="Yogyakarta rice", lat=LAT, lon=LON,
                 min_days=7, max_days=31, mm_per_day=8, premium_bps=PREMIUM_BPS,
                 max_exposure=20 * ONE_GEN):
    vm.sender = owner
    vm.value = 0
    return contract.add_product(name, lat, lon, min_days, max_days, mm_per_day,
                                premium_bps, max_exposure)


def _deploy(vm, owner, settle_delay=SETTLE_DELAY, product=True):
    vm.sender = owner
    vm.value = 0
    vm.warp(BUY_DAY)
    contract = deploy_contract(CONTRACT, vm, settle_delay)
    _warp(vm, BUY_DAY)
    if product:
        assert _add_product(contract, vm, owner) == 1     # 7-day cap: 56 mm
    return contract


def _fund(contract, vm, underwriter, amount=10 * ONE_GEN):
    vm.sender = underwriter
    vm.value = amount
    minted = contract.deposit()
    vm.value = 0
    return minted


def _buy(contract, vm, farmer, threshold=50, insured=2 * ONE_GEN, value=None,
         start=START, end=END, product_id=1, premium_bps=PREMIUM_BPS):
    vm.sender = farmer
    vm.value = insured * premium_bps // 10000 if value is None else value
    try:
        return contract.buy_policy(product_id, start, end, threshold, insured)
    finally:
        vm.value = 0


def _mock(vm, values, status=200):
    vm.clear_mocks()
    vm.mock_web(r".*archive-api\.open-meteo\.com.*", {"status": status, "body": _body(values)})


def test_deposit_and_pool_state(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        assert _fund(contract, vm, underwriter) == 10 * ONE_GEN
        pool = json.loads(contract.pool_state())
        assert pool["capital_wei"] == 10 * ONE_GEN
        assert pool["locked_wei"] == 0
        assert pool["free_wei"] == 10 * ONE_GEN
        assert pool["products"] == 1
        assert contract.shares_of(underwriter) == 10 * ONE_GEN
        assert contract.share_value(underwriter) == 10 * ONE_GEN
        assert contract.quote_premium(1, 2 * ONE_GEN) == ONE_GEN // 5


def test_buy_policy_locks_capital(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        assert _buy(contract, vm, farmer) == 1
        policy = json.loads(contract.get_policy(1))
        assert policy["status"] == "ACTIVE"
        assert policy["days"] == 7
        assert policy["premium_wei"] == ONE_GEN // 5
        assert policy["threshold_mm"] == 50
        pool = json.loads(contract.pool_state())
        assert pool["capital_wei"] == 10 * ONE_GEN + ONE_GEN // 5
        assert pool["locked_wei"] == 2 * ONE_GEN
        assert contract.policy_count() == 1
        assert contract.rainfall_url(1) == (
            "https://archive-api.open-meteo.com/v1/archive?latitude=-7.8000"
            "&longitude=110.3600&start_date=2026-12-01&end_date=2026-12-07"
            "&daily=precipitation_sum&timezone=UTC")


def test_buy_policy_validation(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        with pytest.raises(Exception):   # wrong premium
            _buy(contract, vm, farmer, value=1)
        with pytest.raises(Exception):   # window already started / in the past
            _buy(contract, vm, farmer, start="2026-11-23", end="2026-11-30")
        with pytest.raises(Exception):   # end before start
            _buy(contract, vm, farmer, start="2026-12-07", end="2026-12-01")
        with pytest.raises(Exception):   # window too long
            _buy(contract, vm, farmer, start="2026-12-01", end="2027-06-01")
        with pytest.raises(Exception):   # bad date
            _buy(contract, vm, farmer, start="2026-02-30", end="2026-03-05")
        with pytest.raises(Exception):   # unknown product
            _buy(contract, vm, farmer, product_id=9)
        with pytest.raises(Exception):   # threshold 0
            _buy(contract, vm, farmer, threshold=0)
        assert contract.policy_count() == 0


def test_solvency_guard_on_sale(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter, amount=3 * ONE_GEN)
        _buy(contract, vm, farmer, insured=2 * ONE_GEN)
        # free capital is now 3 + 0.2 - 2 = 1.2 GEN: a second 2 GEN policy must fail
        with pytest.raises(Exception):
            _buy(contract, vm, farmer, insured=2 * ONE_GEN)
        assert _buy(contract, vm, farmer, insured=ONE_GEN) == 2


def test_settle_drought_pays_farmer(env):
    vm, owner, underwriter, farmer, other = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)
        _warp(vm, SETTLE_DAY)
        vm.sender = other            # anyone can settle
        assert contract.settle(1) == "PAID_OUT"
        policy = json.loads(contract.get_policy(1))
        assert policy["observed_mm_x100"] == 700
        assert "7.00 mm" in policy["note"]
        pool = json.loads(contract.pool_state())
        assert pool["locked_wei"] == 0
        assert pool["capital_wei"] == 10 * ONE_GEN + ONE_GEN // 5 - 2 * ONE_GEN
        assert pool["total_paid_out_wei"] == 2 * ONE_GEN
        assert vm.external_sends == [2 * ONE_GEN], "the payout left as one external message"
        assert vm.run_validator() is True
        with pytest.raises(Exception):   # cannot settle twice
            contract.settle(1)


def test_settle_wet_keeps_premium(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, WET)
        _warp(vm, SETTLE_DAY)
        assert contract.settle(1) == "NO_PAYOUT"
        policy = json.loads(contract.get_policy(1))
        assert policy["observed_mm_x100"] == 7150
        pool = json.loads(contract.pool_state())
        assert pool["locked_wei"] == 0
        assert pool["capital_wei"] == 10 * ONE_GEN + ONE_GEN // 5
        # underwriter's shares are now worth deposit + premium
        assert contract.share_value(underwriter) == 10 * ONE_GEN + ONE_GEN // 5


def test_settle_too_early(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)
        _warp(vm, "2026-12-12T23:00:00Z")   # END + 5 days = END + delay: still too early
        with pytest.raises(Exception):
            contract.settle(1)
        assert json.loads(contract.get_policy(1))["status"] == "ACTIVE"
        vm.clear_mocks()


def test_settle_refuses_incomplete_data(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _warp(vm, SETTLE_DAY)
        _mock(vm, [0.8, 1.2, 0.7, 1.2, 1.1, 0.6, None])   # last day missing
        with pytest.raises(Exception):
            contract.settle(1)
        _mock(vm, DRY, status=503)
        with pytest.raises(Exception):
            contract.settle(1)
        policy = json.loads(contract.get_policy(1))
        assert policy["status"] == "ACTIVE"
        assert json.loads(contract.pool_state())["locked_wei"] == 2 * ONE_GEN


def test_validator_tolerance(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, WET)                      # leader sees 71.50 mm
        _warp(vm, SETTLE_DAY)
        contract.settle(1)
        # validator sees 72.10 mm (+0.60): within 2 % / 1 mm, same outcome
        _mock(vm, [12.70, 4.00, 2.00, 8.40, 10.90, 17.30, 16.80])
        assert vm.run_validator() is True
        # validator sees 91.50 mm: outside tolerance
        _mock(vm, [12.70, 4.00, 2.00, 8.40, 10.90, 17.30, 36.20])
        assert vm.run_validator() is False
        # validator sees a total on the other side of the 50 mm threshold
        _mock(vm, [12.70, 4.00, 2.00, 8.40, 10.90, 6.00, 5.00])
        assert vm.run_validator() is False
        # validator cannot reach the API at all
        _mock(vm, WET, status=500)
        assert vm.run_validator() is False
        vm.clear_mocks()


def test_validator_rejects_close_totals_across_threshold(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer, threshold=7)       # threshold 7 mm
        _mock(vm, DRY[:-1] + [1.30])                 # leader: 6.90 mm -> drought
        _warp(vm, SETTLE_DAY)
        assert contract.settle(1) == "PAID_OUT"
        _mock(vm, DRY)                               # validator: 7.00 mm -> no drought
        assert vm.run_validator() is False           # only 0.10 mm apart, but outcome differs
        vm.clear_mocks()


def test_withdraw_respects_locked_capital(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter, amount=3 * ONE_GEN)
        _buy(contract, vm, farmer, insured=2 * ONE_GEN)
        vm.sender = underwriter
        with pytest.raises(Exception):      # all shares = 3.2 GEN, only 1.2 free
            contract.withdraw(3 * ONE_GEN)
        got = contract.withdraw(ONE_GEN)    # 1/3 of the shares
        assert got == (3 * ONE_GEN + ONE_GEN // 5) // 3
        with pytest.raises(Exception):      # farmer holds no shares
            vm.sender = farmer
            contract.withdraw(1)


def test_expire_refunds_premium_only_when_data_is_unavailable(env):
    vm, owner, underwriter, farmer, other = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        vm.sender = other
        _mock(vm, DRY, status=503)             # archive is down
        _warp(vm, "2027-02-05T00:00:00Z")     # END + 60 days: grace not over yet
        with pytest.raises(Exception):
            contract.expire(1)
        _warp(vm, "2027-02-06T00:00:00Z")     # END + 61 days
        assert contract.expire(1) == "EXPIRED"
        policy = json.loads(contract.get_policy(1))
        assert policy["status"] == "EXPIRED"
        assert "premium refunded" in policy["note"]
        pool = json.loads(contract.pool_state())
        assert pool["locked_wei"] == 0
        assert pool["capital_wei"] == 10 * ONE_GEN      # premium went back
        assert pool["total_paid_out_wei"] == 0
        assert json.loads(contract.get_product(1))["exposure_wei"] == 0
        assert vm.run_validator() is True
        _mock(vm, DRY)                        # a validator that DOES see data disagrees
        assert vm.run_validator() is False
        vm.clear_mocks()


# ----------------------------------------------------------------------
# Focused tests for the steward review points
# ----------------------------------------------------------------------
def test_steward_one_day_5000mm_policy_is_rejected(env):
    """A buyer cannot pick a near-certain payout: a one-day policy with a
    5,000 mm threshold is refused, and no product allowing it can exist."""
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        with pytest.raises(Exception):     # one day, 5,000 mm, at the product premium
            _buy(contract, vm, farmer, start="2026-12-01", end="2026-12-01", threshold=5000)
        with pytest.raises(Exception):     # one day with a small threshold: window too short
            _buy(contract, vm, farmer, start="2026-12-01", end="2026-12-01", threshold=5)
        with pytest.raises(Exception):     # allowed window, 5,000 mm threshold
            _buy(contract, vm, farmer, threshold=5000)
        with pytest.raises(Exception):     # one mm above the cap (7 days x 8 mm = 56)
            _buy(contract, vm, farmer, threshold=57)
        assert contract.max_threshold_mm(1, 7) == 56
        # Even the owner cannot approve a product that would allow it.
        with pytest.raises(Exception):     # one-day windows
            _add_product(contract, vm, owner, name="one day", min_days=1, max_days=1)
        with pytest.raises(Exception):     # 5,000 mm per day
            _add_product(contract, vm, owner, name="any threshold", mm_per_day=5000)
        assert contract.policy_count() == 0
        assert json.loads(contract.pool_state())["locked_wei"] == 0
        assert _buy(contract, vm, farmer, threshold=56) == 1     # exactly at the cap is fine


def test_steward_final_day_settlement_is_rejected(env):
    """The entire window must finish first: settle on the final covered day
    is refused even with a settle delay of 0, and works the day after."""
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner, settle_delay=0)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)
        _warp(vm, "2026-12-06T12:00:00Z")      # inside the window
        with pytest.raises(Exception):
            contract.settle(1)
        _warp(vm, "2026-12-07T23:59:00Z")      # the final covered day
        with pytest.raises(Exception):
            contract.settle(1)
        assert json.loads(contract.get_policy(1))["status"] == "ACTIVE"
        assert json.loads(contract.pool_state())["locked_wei"] == 2 * ONE_GEN
        _warp(vm, "2026-12-08T00:00:00Z")      # the day after the final day
        assert contract.settle(1) == "PAID_OUT"
        vm.clear_mocks()


def test_steward_final_day_plus_delay_is_rejected(env):
    """With a settle delay the earliest day is final day + delay + 1."""
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)          # delay 5
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)
        _warp(vm, "2026-12-12T23:59:00Z")      # final day + 5
        with pytest.raises(Exception):
            contract.settle(1)
        _warp(vm, SETTLE_DAY)                  # final day + 6
        assert contract.settle(1) == "PAID_OUT"
        vm.clear_mocks()


def test_steward_payable_policy_after_grace_period_is_paid_not_refunded(env):
    """Expiry cannot cancel a claim: a policy that is payable after the
    grace period is paid in full by expire(), not refunded."""
    vm, owner, underwriter, farmer, other = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)                         # valid data: 7.00 mm < 50 mm
        _warp(vm, "2027-03-01T00:00:00Z")     # well past END + 60 days
        vm.sender = other                      # anyone, e.g. an underwriter, calls expire
        assert contract.expire(1) == "PAID_OUT"
        policy = json.loads(contract.get_policy(1))
        assert policy["status"] == "PAID_OUT"
        assert policy["observed_mm_x100"] == 700
        assert "after the grace period" in policy["note"]
        pool = json.loads(contract.pool_state())
        assert pool["total_paid_out_wei"] == 2 * ONE_GEN
        assert vm.external_sends == [2 * ONE_GEN], "the payout left as one external message"
        assert pool["capital_wei"] == 10 * ONE_GEN + ONE_GEN // 5 - 2 * ONE_GEN
        assert pool["locked_wei"] == 0
        assert vm.run_validator() is True
        with pytest.raises(Exception):         # already closed
            contract.expire(1)
        vm.clear_mocks()


def test_settle_still_pays_after_grace_period(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, DRY)
        _warp(vm, "2027-03-01T00:00:00Z")
        assert contract.settle(1) == "PAID_OUT"
        vm.clear_mocks()


def test_expire_after_grace_with_wet_data_keeps_premium(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        _mock(vm, WET)
        _warp(vm, "2027-03-01T00:00:00Z")
        assert contract.expire(1) == "NO_PAYOUT"
        pool = json.loads(contract.pool_state())
        assert pool["capital_wei"] == 10 * ONE_GEN + ONE_GEN // 5
        assert pool["total_paid_out_wei"] == 0
        vm.clear_mocks()


# ----------------------------------------------------------------------
# Coverage product rules
# ----------------------------------------------------------------------
def test_only_owner_approves_products(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner, product=False)
        _fund(contract, vm, underwriter)
        with pytest.raises(Exception):      # no product yet: nothing can be bought
            _buy(contract, vm, farmer)
        with pytest.raises(Exception):      # a farmer cannot approve a product
            _add_product(contract, vm, farmer)
        assert _add_product(contract, vm, owner) == 1
        product = json.loads(contract.get_product(1))
        assert product["active"] is True and product["premium_bps"] == PREMIUM_BPS
        assert len(json.loads(contract.list_products())) == 1
        assert _buy(contract, vm, farmer) == 1
        policy = json.loads(contract.get_policy(1))
        assert policy["product_id"] == 1
        assert policy["lat_e4"] == LAT and policy["lon_e4"] == LON


def test_product_parameter_guards(env):
    vm, owner, _, _, _ = env
    with vm.activate():
        contract = _deploy(vm, owner, product=False)
        for kwargs in ({"min_days": 6}, {"max_days": 93}, {"min_days": 20, "max_days": 10},
                       {"mm_per_day": 0}, {"mm_per_day": 11}, {"premium_bps": 99},
                       {"premium_bps": 5001}, {"max_exposure": 0}, {"lat": 950000},
                       {"lon": 1900000}, {"name": "  "}):
            with pytest.raises(Exception):
                _add_product(contract, vm, owner, **kwargs)
        assert json.loads(contract.pool_state())["products"] == 0


def test_product_window_and_premium_rules(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        # second product: longer windows, cheaper threshold cap, higher premium
        assert _add_product(contract, vm, owner, name="Kupang dryland", lat=-101800, lon=1236100,
                            min_days=14, max_days=62, mm_per_day=4, premium_bps=1500) == 2
        with pytest.raises(Exception):      # 7 days is below product 2's minimum
            _buy(contract, vm, farmer, product_id=2, premium_bps=1500)
        with pytest.raises(Exception):      # 32 days is above product 1's maximum
            _buy(contract, vm, farmer, start="2026-12-01", end="2027-01-01")
        with pytest.raises(Exception):      # product 2 premium is 15 %, not 10 %
            _buy(contract, vm, farmer, product_id=2, start="2026-12-01", end="2026-12-14")
        assert contract.quote_premium(2, 2 * ONE_GEN) == 3 * ONE_GEN // 10
        assert _buy(contract, vm, farmer, product_id=2, start="2026-12-01", end="2026-12-14",
                    threshold=56, premium_bps=1500) == 1
        policy = json.loads(contract.get_policy(1))
        assert policy["premium_wei"] == 3 * ONE_GEN // 10
        assert policy["lat_e4"] == -101800      # location comes from the product


def test_product_exposure_cap_and_release(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner, product=False)
        _fund(contract, vm, underwriter)
        _add_product(contract, vm, owner, max_exposure=3 * ONE_GEN)
        _buy(contract, vm, farmer, insured=2 * ONE_GEN)
        with pytest.raises(Exception):      # 2 + 2 > 3 GEN cap, although the pool could cover it
            _buy(contract, vm, farmer, insured=2 * ONE_GEN)
        assert json.loads(contract.get_product(1))["exposure_wei"] == 2 * ONE_GEN
        _mock(vm, WET)
        _warp(vm, SETTLE_DAY)
        contract.settle(1)
        assert json.loads(contract.get_product(1))["exposure_wei"] == 0
        vm.clear_mocks()


def test_closed_product_sells_nothing_new(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        with pytest.raises(Exception):
            vm.sender = farmer
            contract.set_product_active(1, False)
        vm.sender = owner
        contract.set_product_active(1, False)
        with pytest.raises(Exception):
            _buy(contract, vm, farmer)
        _mock(vm, DRY)                      # the policy already sold still settles
        _warp(vm, SETTLE_DAY)
        assert contract.settle(1) == "PAID_OUT"
        vm.clear_mocks()


def test_constructor_guard(env):
    vm, owner, _, _, _ = env
    with vm.activate():
        vm.sender = owner
        vm.value = 0
        vm.warp(BUY_DAY)
        with pytest.raises(Exception):
            deploy_contract(CONTRACT, vm, 31)
