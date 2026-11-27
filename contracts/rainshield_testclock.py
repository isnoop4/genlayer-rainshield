# { "Depends": "py-genlayer:1jb45aa8ynh2a9c9xn3b7qqh8sm5q93hwfp7jqmwsfhh8jpz09h6" }
"""TEST INSTANCE - NOT THE PRODUCTION CONTRACT.

Generated from contracts/rainshield.py with one change: an owner-set clock
offset (clock_offset_days) so the settle path can be exercised on past, real
rainfall windows without waiting. See README, "Settle-path test instance".

RainShield — parametric rain insurance for smallholder farmers on GenLayer.

A farmer buys a policy for a location (lat/lon), a coverage window
(start/end date, UTC days) and a rainfall threshold in millimetres, paying
a premium in GEN. Underwriters fund one shared pool. After the window ends
anyone calls settle(policy_id):

  1. The contract itself fetches the observed daily rainfall for that
     location and window from the public Open-Meteo archive API
     (no API key) with gl.nondet.web.get().
  2. Every validator re-fetches and re-sums it. They agree when the two
     totals are within a tolerance (1 mm or 2 %, whichever is larger) AND
     both land on the same side of the policy threshold. Consensus is on
     the number and on the payout outcome — not on strict byte equality,
     because weather re-analysis values can differ slightly between calls.
  3. Payout is automatic: total rainfall below the threshold (drought)
     pays the insured amount to the farmer; otherwise the premium stays in
     the pool for the underwriters.

No claims adjuster, no dispute court, and no LLM: the outcome is a number
from a public source, so the settlement note is built deterministically.

Pool accounting is share-based. deposit() mints shares at the current
share price, withdraw() burns them. Premiums raise the share price,
payouts lower it. Solvency guard: a policy is only sold if the pool's
free capital (capital minus insured amounts already locked for active
policies) covers its full insured amount, and underwriters can only
withdraw free capital.

Units: money is GEN in wei (1 GEN = 10**18 wei). Coordinates are integers
in degrees x 10,000 (e.g. -7.8 -> -78000). Thresholds are whole
millimetres. Observed rainfall is stored in hundredths of a millimetre.
"""
import datetime
import json

from genlayer import *


ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
MAX_WINDOW_DAYS = 92
MAX_THRESHOLD_MM = 5000
MAX_PREMIUM_BPS = 5000
MAX_SETTLE_DELAY_DAYS = 30
MAX_CLOCK_OFFSET_DAYS = 400  # test instance only
EXPIRE_GRACE_DAYS = 60
TOLERANCE_MIN_X100 = 100   # 1.00 mm
TOLERANCE_PCT = 2          # or 2 % of the leader's total, whichever is larger


# ----------------------------------------------------------------------
# Pure helpers (deterministic, no storage access)
# ----------------------------------------------------------------------
def _parse_date(text: str) -> int:
    """'YYYY-MM-DD' -> day number (days since 1970-01-01). Raises ValueError."""
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError("date must be YYYY-MM-DD")
    year, month, day = int(text[0:4]), int(text[5:7]), int(text[8:10])
    if year < 2000 or year > 2200 or month < 1 or month > 12 or day < 1:
        raise ValueError("date out of range")
    leap = (year % 4 == 0 and year % 100 != 0) or year % 400 == 0
    month_days = [31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if day > month_days[month - 1]:
        raise ValueError("day out of range for month")
    # Howard Hinnant's days_from_civil
    y = year - 1 if month <= 2 else year
    era = y // 400
    yoe = y - era * 400
    mp = month - 3 if month > 2 else month + 9
    doy = (153 * mp + 2) // 5 + day - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _coord(value_e4: int) -> str:
    """Degrees x 10,000 as an integer -> '-7.8000' (no floats involved)."""
    sign = "-" if value_e4 < 0 else ""
    mag = -value_e4 if value_e4 < 0 else value_e4
    return sign + str(mag // 10000) + "." + str(mag % 10000).rjust(4, "0")


def _to_x100(value) -> int:
    """One daily precipitation value (mm) -> hundredths of a mm, or -1 if
    the value is missing / malformed. Decimal strings are parsed without
    floats so every validator computes the identical integer."""
    if value is None or isinstance(value, bool):
        return -1
    if isinstance(value, int):
        return value * 100 if value >= 0 else -1
    text = str(value).strip()
    if text == "" or text.startswith("-"):
        return -1
    if "e" in text or "E" in text:
        try:
            return int(round(float(text) * 100))
        except ValueError:
            return -1
    whole, _, frac = text.partition(".")
    if whole == "":
        whole = "0"
    frac = (frac + "000")[:3]
    if not whole.isdigit() or not frac.isdigit():
        return -1
    x1000 = int(whole) * 1000 + int(frac)
    return (x1000 + 5) // 10


def _fmt_mm(x100: int) -> str:
    return str(x100 // 100) + "." + str(x100 % 100).rjust(2, "0")


def _build_url(lat_e4: int, lon_e4: int, start_date: str, end_date: str) -> str:
    return (ARCHIVE_URL
            + "?latitude=" + _coord(lat_e4)
            + "&longitude=" + _coord(lon_e4)
            + "&start_date=" + start_date
            + "&end_date=" + end_date
            + "&daily=precipitation_sum&timezone=UTC")


def _read_rainfall(url: str, expected_days: int) -> dict:
    """Fetch + sum daily precipitation. Runs inside the non-deterministic
    block on the leader and again on every validator."""
    resp = gl.nondet.web.get(url)
    if resp.status != 200:
        return {"status": "UNREACHABLE", "total_x100": 0, "days": 0,
                "detail": "HTTP " + str(resp.status)}
    body = resp.body
    text = body.decode("utf-8", "ignore") if isinstance(body, bytes) else str(body)
    try:
        data = json.loads(text, parse_float=str)
    except ValueError:
        return {"status": "UNREACHABLE", "total_x100": 0, "days": 0,
                "detail": "response is not JSON"}
    if not isinstance(data, dict) or data.get("error"):
        return {"status": "UNREACHABLE", "total_x100": 0, "days": 0,
                "detail": "API error payload"}
    daily = data.get("daily")
    if not isinstance(daily, dict):
        return {"status": "UNREACHABLE", "total_x100": 0, "days": 0,
                "detail": "no daily block"}
    values = daily.get("precipitation_sum")
    if not isinstance(values, list) or len(values) != expected_days:
        return {"status": "NOT_READY", "total_x100": 0, "days": 0,
                "detail": "expected " + str(expected_days) + " daily values"}
    total = 0
    for value in values:
        x100 = _to_x100(value)
        if x100 < 0:
            return {"status": "NOT_READY", "total_x100": 0, "days": 0,
                    "detail": "a day in the window has no rainfall value yet"}
        total += x100
    return {"status": "OK", "total_x100": total, "days": len(values), "detail": ""}


class RainShieldTestClock(gl.Contract):
    owner: Address
    premium_bps: u256
    settle_delay_days: u256
    clock_offset_days: u256  # TEST INSTANCE ONLY: days subtracted from the real date
    next_policy_id: u256
    # Pool: capital = all GEN owned by underwriters (deposits + earned
    # premiums - payouts). locked = insured amounts of ACTIVE policies.
    pool_capital: u256
    pool_locked: u256
    total_shares: u256
    # key: canonical hex of the underwriter address -> shares
    shares: TreeMap[str, u256]
    policies: TreeMap[u256, str]
    policy_ids: DynArray[u256]
    total_paid_out: u256
    total_premiums: u256

    def __init__(self, premium_bps: u256, settle_delay_days: u256, clock_offset_days: u256):
        if premium_bps == u256(0) or premium_bps > u256(MAX_PREMIUM_BPS):
            raise gl.vm.UserError("premium_bps must be 1-5000 (0.01 % - 50 %)")
        if settle_delay_days > u256(MAX_SETTLE_DELAY_DAYS):
            raise gl.vm.UserError("settle_delay_days must be 0-30")
        self.owner = gl.message.sender_address
        self.premium_bps = premium_bps
        self.settle_delay_days = settle_delay_days
        if clock_offset_days > u256(MAX_CLOCK_OFFSET_DAYS):
            raise gl.vm.UserError("clock_offset_days must be 0-400")
        self.clock_offset_days = clock_offset_days
        self.next_policy_id = u256(1)
        self.pool_capital = u256(0)
        self.pool_locked = u256(0)
        self.total_shares = u256(0)
        self.total_paid_out = u256(0)
        self.total_premiums = u256(0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _addr_key(self, addr) -> str:
        # Canonical key: lowercase hex of the 20 raw bytes. Arguments can
        # arrive as an SDK Address, raw bytes (direct-mode tests) or a
        # "0x..." string — all must map to the same key.
        if isinstance(addr, str):
            return Address(addr).as_bytes.hex()
        raw = addr.as_bytes if hasattr(addr, "as_bytes") else bytes(addr)
        return raw.hex()

    def _real_today(self) -> int:
        try:
            return _parse_date(str(gl.message_raw["datetime"])[:10])
        except (ValueError, KeyError, TypeError):
            return _parse_date(datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"))

    def _today(self) -> int:
        # TEST INSTANCE ONLY: the contract's date is the real date moved back
        # by clock_offset_days, so a policy can be bought for a window that is
        # already in the past and settled the same day. Rainfall data, the
        # validator comparison and the payout logic are unchanged.
        return self._real_today() - int(self.clock_offset_days)

    def _policy(self, policy_id: u256) -> dict:
        raw = self.policies.get(policy_id, "")
        if raw == "":
            raise gl.vm.UserError("Policy not found")
        return json.loads(raw)

    def _free_capital(self) -> u256:
        return self.pool_capital - self.pool_locked

    def _pay(self, addr_key: str, amount: u256) -> None:
        gl.get_contract_at(Address("0x" + addr_key)).emit_transfer(value=amount)

    # ------------------------------------------------------------------
    # Underwriters: fund and leave the pool
    # ------------------------------------------------------------------
    @gl.public.write.payable
    def deposit(self) -> u256:
        value = gl.message.value
        if value == u256(0):
            raise gl.vm.UserError("Deposit must be > 0")
        if self.total_shares == u256(0):
            minted = value
        else:
            if self.pool_capital == u256(0):
                raise gl.vm.UserError("Pool has shares but no capital; cannot price a deposit")
            minted = value * self.total_shares // self.pool_capital
        if minted == u256(0):
            raise gl.vm.UserError("Deposit too small for one share")
        key = self._addr_key(gl.message.sender_address)
        self.shares[key] = self.shares.get(key, u256(0)) + minted
        self.total_shares = self.total_shares + minted
        self.pool_capital = self.pool_capital + value
        return minted

    @gl.public.write
    def withdraw(self, share_amount: u256) -> u256:
        key = self._addr_key(gl.message.sender_address)
        owned = self.shares.get(key, u256(0))
        if share_amount == u256(0) or share_amount > owned:
            raise gl.vm.UserError("share_amount must be 1..your shares")
        amount = share_amount * self.pool_capital // self.total_shares
        if amount == u256(0):
            raise gl.vm.UserError("Shares are worth less than 1 wei")
        if amount > self._free_capital():
            raise gl.vm.UserError("Solvency guard: that capital is locked behind active policies")
        self.shares[key] = owned - share_amount
        self.total_shares = self.total_shares - share_amount
        self.pool_capital = self.pool_capital - amount
        self._pay(key, amount)
        return amount

    # ------------------------------------------------------------------
    # Farmers: buy a policy
    # ------------------------------------------------------------------
    @gl.public.view
    def quote_premium(self, insured_wei: u256) -> u256:
        return insured_wei * self.premium_bps // u256(10000)

    @gl.public.write.payable
    def buy_policy(self, lat_e4: int, lon_e4: int, start_date: str,
                   end_date: str, threshold_mm: u256, insured_wei: u256) -> u256:
        start_date = start_date.strip()
        end_date = end_date.strip()
        if lat_e4 < -900000 or lat_e4 > 900000:
            raise gl.vm.UserError("lat_e4 must be within -900000..900000 (degrees x 10,000)")
        if lon_e4 < -1800000 or lon_e4 > 1800000:
            raise gl.vm.UserError("lon_e4 must be within -1800000..1800000 (degrees x 10,000)")
        try:
            start_day = _parse_date(start_date)
            end_day = _parse_date(end_date)
        except ValueError:
            raise gl.vm.UserError("Dates must be valid YYYY-MM-DD")
        if end_day < start_day:
            raise gl.vm.UserError("end_date must not be before start_date")
        days = end_day - start_day + 1
        if days > MAX_WINDOW_DAYS:
            raise gl.vm.UserError("Coverage window must be at most 92 days")
        if start_day <= self._today():
            raise gl.vm.UserError("Coverage must start after today (no cover for known weather)")
        if threshold_mm == u256(0) or threshold_mm > u256(MAX_THRESHOLD_MM):
            raise gl.vm.UserError("threshold_mm must be 1-5000")
        if insured_wei == u256(0):
            raise gl.vm.UserError("insured_wei must be > 0")
        premium = insured_wei * self.premium_bps // u256(10000)
        if premium == u256(0):
            raise gl.vm.UserError("Insured amount too small: premium rounds to 0")
        if gl.message.value != premium:
            raise gl.vm.UserError("Payment must equal the premium exactly (see quote_premium)")
        if insured_wei > self._free_capital():
            raise gl.vm.UserError("Solvency guard: pool free capital cannot cover this policy")

        policy_id = self.next_policy_id
        self.next_policy_id = policy_id + u256(1)
        record = {
            "id": int(policy_id),
            "farmer": self._addr_key(gl.message.sender_address),
            "lat_e4": int(lat_e4),
            "lon_e4": int(lon_e4),
            "start_date": start_date,
            "end_date": end_date,
            "days": days,
            "threshold_mm": int(threshold_mm),
            "insured_wei": int(insured_wei),
            "premium_wei": int(premium),
            "status": "ACTIVE",
            "observed_mm_x100": -1,
            "note": "",
        }
        self.policies[policy_id] = json.dumps(record)
        self.policy_ids.append(policy_id)
        # Premium joins the pool now; the insured amount is locked until
        # the policy is settled or expired.
        self.pool_capital = self.pool_capital + premium
        self.pool_locked = self.pool_locked + insured_wei
        self.total_premiums = self.total_premiums + premium
        return policy_id

    # ------------------------------------------------------------------
    # Settlement: the contract reads the rainfall itself
    # ------------------------------------------------------------------
    @gl.public.write
    def settle(self, policy_id: u256) -> str:
        policy = self._policy(policy_id)
        if policy["status"] != "ACTIVE":
            raise gl.vm.UserError("Policy is already " + policy["status"])
        end_day = _parse_date(policy["end_date"])
        if self._today() < end_day + int(self.settle_delay_days):
            raise gl.vm.UserError("Too early: wait until the window has ended plus the settle delay")

        url = _build_url(policy["lat_e4"], policy["lon_e4"],
                         policy["start_date"], policy["end_date"])
        expected_days = int(policy["days"])
        threshold_x100 = int(policy["threshold_mm"]) * 100

        def read() -> dict:
            return _read_rainfall(url, expected_days)

        def validate(leader_result) -> bool:
            if not isinstance(leader_result, gl.vm.Return):
                return False
            leader = leader_result.calldata
            if not isinstance(leader, dict):
                return False
            own = read()
            if leader.get("status") != own.get("status"):
                return False
            if own.get("status") != "OK":
                return True
            try:
                leader_total = int(leader.get("total_x100", -1))
                own_total = int(own.get("total_x100", -1))
            except (ValueError, TypeError):
                return False
            if leader_total < 0 or int(leader.get("days", 0)) != expected_days:
                return False
            # The payout outcome must be identical...
            if (leader_total < threshold_x100) != (own_total < threshold_x100):
                return False
            # ...and the totals must be close.
            tolerance = leader_total * TOLERANCE_PCT // 100
            if tolerance < TOLERANCE_MIN_X100:
                tolerance = TOLERANCE_MIN_X100
            diff = leader_total - own_total
            if diff < 0:
                diff = -diff
            return diff <= tolerance

        result = gl.vm.run_nondet_unsafe(read, validate)
        status = str(result.get("status", "UNREACHABLE"))
        if status != "OK":
            raise gl.vm.UserError("Rainfall data not available (" + status + "): "
                                  + str(result.get("detail", "")) + ". Try again later.")
        total_x100 = int(result.get("total_x100", 0))

        insured = u256(int(policy["insured_wei"]))
        drought = total_x100 < threshold_x100
        policy["observed_mm_x100"] = total_x100
        self.pool_locked = self.pool_locked - insured
        if drought:
            policy["status"] = "PAID_OUT"
            policy["note"] = ("Observed " + _fmt_mm(total_x100) + " mm over "
                              + str(expected_days) + " day(s), below the "
                              + str(policy["threshold_mm"])
                              + " mm threshold: drought payout sent to the farmer.")
            self.pool_capital = self.pool_capital - insured
            self.total_paid_out = self.total_paid_out + insured
            self.policies[policy_id] = json.dumps(policy)
            self._pay(policy["farmer"], insured)
        else:
            policy["status"] = "NO_PAYOUT"
            policy["note"] = ("Observed " + _fmt_mm(total_x100) + " mm over "
                              + str(expected_days) + " day(s), at or above the "
                              + str(policy["threshold_mm"])
                              + " mm threshold: no payout, premium stays in the pool.")
            self.policies[policy_id] = json.dumps(policy)
        return policy["status"]

    @gl.public.write
    def expire(self, policy_id: u256) -> u256:
        """Safety valve: if a policy could not be settled for 60 days after
        its window (data source gone), anyone can cancel it. The farmer gets
        the premium back and the locked capital is released."""
        policy = self._policy(policy_id)
        if policy["status"] != "ACTIVE":
            raise gl.vm.UserError("Policy is already " + policy["status"])
        end_day = _parse_date(policy["end_date"])
        if self._today() < end_day + EXPIRE_GRACE_DAYS:
            raise gl.vm.UserError("Policy can only be expired 60 days after its window ends")
        insured = u256(int(policy["insured_wei"]))
        premium = u256(int(policy["premium_wei"]))
        self.pool_locked = self.pool_locked - insured
        refund = premium
        if refund > self._free_capital():
            refund = self._free_capital()
        policy["status"] = "EXPIRED"
        policy["note"] = "Never settled within 60 days of the window end: premium refunded."
        self.policies[policy_id] = json.dumps(policy)
        if refund > u256(0):
            self.pool_capital = self.pool_capital - refund
            self._pay(policy["farmer"], refund)
        return refund

    # ------------------------------------------------------------------
    # Views
    # ------------------------------------------------------------------
    @gl.public.view
    def get_policy(self, policy_id: u256) -> str:
        return self.policies.get(policy_id, "")

    @gl.public.view
    def list_policies(self) -> str:
        out = []
        for policy_id in self.policy_ids:
            raw = self.policies.get(policy_id, "")
            if raw != "":
                out.append(json.loads(raw))
        return json.dumps(out)

    @gl.public.view
    def policy_count(self) -> u256:
        return u256(len(self.policy_ids))

    @gl.public.write
    def set_clock_offset_days(self, days: u256) -> None:
        """TEST INSTANCE ONLY. Owner moves the contract's date back by `days`."""
        if self._addr_key(gl.message.sender_address) != self._addr_key(self.owner):
            raise gl.vm.UserError("Only the owner can move the test clock")
        if days > u256(MAX_CLOCK_OFFSET_DAYS):
            raise gl.vm.UserError("clock_offset_days must be 0-400")
        self.clock_offset_days = days

    @gl.public.view
    def get_clock_offset_days(self) -> int:
        return int(self.clock_offset_days)

    @gl.public.view
    def rainfall_url(self, policy_id: u256) -> str:
        """The exact public URL settle() will fetch for this policy."""
        policy = self._policy(policy_id)
        return _build_url(policy["lat_e4"], policy["lon_e4"],
                          policy["start_date"], policy["end_date"])

    @gl.public.view
    def pool_state(self) -> str:
        return json.dumps({
            "capital_wei": int(self.pool_capital),
            "locked_wei": int(self.pool_locked),
            "free_wei": int(self._free_capital()),
            "total_shares": int(self.total_shares),
            "premium_bps": int(self.premium_bps),
            "settle_delay_days": int(self.settle_delay_days),
            "total_premiums_wei": int(self.total_premiums),
            "total_paid_out_wei": int(self.total_paid_out),
            "policies": len(self.policy_ids),
        })

    @gl.public.view
    def shares_of(self, underwriter: Address) -> u256:
        return self.shares.get(self._addr_key(underwriter), u256(0))

    @gl.public.view
    def share_value(self, underwriter: Address) -> u256:
        """Current GEN value (wei) of an underwriter's shares."""
        if self.total_shares == u256(0):
            return u256(0)
        owned = self.shares.get(self._addr_key(underwriter), u256(0))
        return owned * self.pool_capital // self.total_shares

    @gl.public.view
    def contract_balance(self) -> u256:
        return self.balance

    # ------------------------------------------------------------------
    # Admin
    # ------------------------------------------------------------------
    @gl.public.write
    def set_premium_bps(self, new_premium_bps: u256) -> None:
        """Owner sets the premium rate for FUTURE policies only."""
        if gl.message.sender_address != self.owner:
            raise gl.vm.UserError("Only owner")
        if new_premium_bps == u256(0) or new_premium_bps > u256(MAX_PREMIUM_BPS):
            raise gl.vm.UserError("premium_bps must be 1-5000")
        self.premium_bps = new_premium_bps
