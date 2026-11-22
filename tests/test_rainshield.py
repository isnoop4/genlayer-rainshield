"""Direct-mode tests for RainShield (no server, no network).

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
SETTLE_DAY = "2026-12-12T02:00:00Z"   # END + 5 days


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
    owner, underwriter, farmer, other = create_test_addresses(4)
    return vm, owner, underwriter, farmer, other


def _deploy(vm, owner):
    vm.sender = owner
    vm.value = 0
    vm.warp(BUY_DAY)
    contract = deploy_contract(CONTRACT, vm, PREMIUM_BPS, SETTLE_DELAY)
    _warp(vm, BUY_DAY)
    return contract


def _fund(contract, vm, underwriter, amount=10 * ONE_GEN):
    vm.sender = underwriter
    vm.value = amount
    minted = contract.deposit()
    vm.value = 0
    return minted


def _buy(contract, vm, farmer, threshold=50, insured=2 * ONE_GEN, value=None,
         start=START, end=END, lat=LAT, lon=LON):
    vm.sender = farmer
    vm.value = insured * PREMIUM_BPS // 10000 if value is None else value
    try:
        return contract.buy_policy(lat, lon, start, end, threshold, insured)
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
        assert pool["premium_bps"] == PREMIUM_BPS
        assert contract.shares_of(underwriter) == 10 * ONE_GEN
        assert contract.share_value(underwriter) == 10 * ONE_GEN
        assert contract.quote_premium(2 * ONE_GEN) == ONE_GEN // 5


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
        with pytest.raises(Exception):   # latitude out of range
            _buy(contract, vm, farmer, lat=950000)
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
        _warp(vm, "2026-12-11T23:00:00Z")   # END + 4 days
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


def test_expire_refunds_premium(env):
    vm, owner, underwriter, farmer, other = env
    with vm.activate():
        contract = _deploy(vm, owner)
        _fund(contract, vm, underwriter)
        _buy(contract, vm, farmer)
        vm.sender = other
        _warp(vm, "2027-01-15T00:00:00Z")     # < END + 60 days
        with pytest.raises(Exception):
            contract.expire(1)
        _warp(vm, "2027-02-05T00:00:00Z")     # END + 60 days
        assert contract.expire(1) == ONE_GEN // 5
        assert json.loads(contract.get_policy(1))["status"] == "EXPIRED"
        pool = json.loads(contract.pool_state())
        assert pool["locked_wei"] == 0
        assert pool["capital_wei"] == 10 * ONE_GEN


def test_admin_and_constructor_guards(env):
    vm, owner, underwriter, farmer, _ = env
    with vm.activate():
        contract = _deploy(vm, owner)
        vm.sender = farmer
        with pytest.raises(Exception):
            contract.set_premium_bps(500)
        vm.sender = owner
        contract.set_premium_bps(500)
        assert json.loads(contract.pool_state())["premium_bps"] == 500
        with pytest.raises(Exception):
            contract.set_premium_bps(0)
        with pytest.raises(Exception):
            deploy_contract(CONTRACT, vm, 0, SETTLE_DELAY)
