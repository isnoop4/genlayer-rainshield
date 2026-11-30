// RainShield v2: deploy + seed the production contract, or deploy + run the
// clearly separate TEST INSTANCE (owner-set clock offset) that proves the
// settle and expiry paths on real past rainfall.
//
// Usage:
//   PRIVATE_KEY=0x<testnet key> MODE=production node deploy/v2.mjs
//   PRIVATE_KEY=0x<testnet key> MODE=test       node deploy/v2.mjs
// The key is read from the environment only and never printed or written.
// The script is resumable: every step is recorded in the results file as soon
// as its transaction hash is known, and a recorded step is never sent again.
import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const RPC_URL = process.env.RPC_URL || "https://studio.genlayer.com/api";
const MODE = process.env.MODE || "";
const PRIVATE_KEY = (process.env.PRIVATE_KEY || "").trim();
if (MODE !== "production" && MODE !== "test") { console.error("MODE must be production or test"); process.exit(2); }
if (!/^0x[0-9a-fA-F]{64}$/.test(PRIVATE_KEY)) { console.error("PRIVATE_KEY env must be 0x + 64 hex (testnet-only key)"); process.exit(2); }

const { createAccount, createClient, generatePrivateKey } = await import("genlayer-js");
const { studionet } = await import("genlayer-js/chains");
const { TransactionStatus } = await import("genlayer-js/types");
const account = createAccount(PRIVATE_KEY);
const client = createClient({ chain: studionet, endpoint: RPC_URL, account });
const GEN = 10n ** 18n;
const FILE = path.join(ROOT, MODE === "production" ? "deployment.json" : "testclock-results.json");

let out;
try { out = JSON.parse(await readFile(FILE, "utf-8")); } catch { out = null; }
if (!out || out.version !== 2) {
  out = { version: 2, network: "studionet", chainId: 61999, rpc: RPC_URL, deployer: account.address,
    note: MODE === "test" ? "TEST INSTANCE with an owner-set clock offset; not the production contract" : "RainShield v2 production contract",
    steps: [] };
}
const save = () => writeFile(FILE, JSON.stringify(out, (k, v) => typeof v === "bigint" ? v.toString() : v, 2) + "\n");
const done = (label) => out.steps.find((s) => s.label === label);
let CONTRACT = out.contractAddress || "";

async function finish(step, expectError) {
  let status = "TIMEOUT";
  try {
    await client.waitForTransactionReceipt({ hash: step.tx, status: TransactionStatus.FINALIZED, retries: 180, interval: 5000 });
    status = "FINALIZED";
  } catch (e) { console.log(`  wait: ${String(e.message).slice(0, 160)}`); }
  let t = {};
  for (let i = 0; i < 5; i++) { try { t = await client.getTransaction({ hash: step.tx }); break; } catch { await new Promise((r) => setTimeout(r, 4000)); } }
  step.status = t.statusName || status;
  step.result = t.resultName || t.result_name;
  step.execution = t.txExecutionResultName;
  step.expected = expectError ? "REJECTED (contract error)" : "SUCCESS";
  await save();
  console.log(`  ${step.label}: ${step.tx} ${step.status} ${step.result || ""} ${step.execution || ""}`);
  const ok = expectError ? step.execution === "FINISHED_WITH_ERROR" : step.execution === "FINISHED_WITH_RETURN";
  if (step.status !== "FINALIZED" || !ok) throw new Error(`${step.label}: unexpected outcome ${step.status} / ${step.execution}`);
  return t;
}
// Balances straight from the chain. A payout counts only if the GEN arrived.
async function balanceOf(address) {
  const r = await fetch(RPC_URL, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "eth_getBalance", params: [address, "latest"] }) });
  const j = await r.json();
  if (j.error) throw new Error("eth_getBalance failed: " + j.error.message);
  return BigInt(j.result);
}
async function fund(address) {
  const r = await fetch(RPC_URL, { method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "sim_fundAccount", params: [address, 10 * 1e18] }) });
  const j = await r.json();
  if (j.error) throw new Error("sim_fundAccount failed: " + j.error.message);
}
// A step that must pay `payout.amount` wei to `payout.payee`: balances are
// read before and after, and the run stops unless the GEN arrived. The
// payee here never sends the transaction itself, so its balance must rise
// by exactly the payout.
async function paying(label, functionName, args, payout) {
  if (done(label)?.payout?.arrived) { console.log(`  skip (already sent): ${label}`); return; }
  const before = { payee: await balanceOf(payout.payee), contract: await balanceOf(CONTRACT) };
  await write(label, functionName, args);
  const after = { payee: await balanceOf(payout.payee), contract: await balanceOf(CONTRACT) };
  const payeeChange = after.payee - before.payee, contractChange = after.contract - before.contract;
  const arrived = payeeChange === payout.amount && contractChange === -payout.amount;
  done(label).payout = { payee: payout.payee, amount: payout.amount, payeeIsSender: false,
    before, after, payeeChange, contractChange, arrived };
  await save();
  console.log(`    balance: payee ${payeeChange} wei, contract ${contractChange} wei, arrived ${arrived}`);
  if (!arrived) throw new Error(`${label}: the payout did not arrive in the payee's balance; stopping`);
}
async function write(label, functionName, args, value = 0n, expectError = false, who = client) {
  const prior = done(label);
  if (prior) {
    // Never send a recorded step again. If its outcome was not confirmed
    // (the run was interrupted), confirm it now before moving on.
    if (prior.status === "FINALIZED" && prior.execution) { console.log(`  skip (already sent): ${label}`); return; }
    console.log(`  confirming an earlier, unconfirmed send: ${label}`);
    await finish(prior, expectError); return;
  }
  let est;
  try { est = await who.estimateTransactionFeesForWrite({ address: CONTRACT, functionName, args, value }); }
  catch { est = await who.estimateTransactionFees(); }
  const fees = { distribution: est.distribution, feeValue: est.feeValue };
  if (est.messageAllocations) fees.messageAllocations = est.messageAllocations;
  const hash = await who.writeContract({ address: CONTRACT, functionName, args, value, fees });
  const step = { label, method: functionName, args, valueWei: value.toString(), from: who.account.address, tx: hash };
  out.steps.push(step); await save();
  await finish(step, expectError);
}
const read = (functionName, args = []) => client.readContract({ address: CONTRACT, functionName, args });

async function deploy(file, args, label) {
  if (CONTRACT) { console.log("  contract already deployed:", CONTRACT); return; }
  const code = await readFile(path.join(ROOT, "contracts", file), "utf-8");
  const est = await client.estimateTransactionFees();
  const hash = await client.deployContract({ code, args, fees: { distribution: est.distribution, feeValue: est.feeValue } });
  const step = { label, method: "deploy", args, tx: hash };
  out.steps.push(step); out.deployTx = hash; await save();
  const t = await finish(step, false);
  CONTRACT = t?.to_address || t?.recipient;
  if (!/^0x[0-9a-fA-F]{40}$/.test(CONTRACT || "")) throw new Error("could not resolve the contract address");
  out.contractAddress = CONTRACT;
  out.explorer = `https://explorer-studio.genlayer.com/address/${CONTRACT}`;
  await save();
}
async function buy(label, productId, start, end, threshold, insured, who = client) {
  if (done(label)) { await write(label, "buy_policy", [productId, start, end, threshold, insured], 0n, false, who); return; }
  const premium = BigInt(await read("quote_premium", [productId, insured]));
  await write(label, "buy_policy", [productId, start, end, threshold, insured], premium, false, who);
}
async function snapshot() {
  out.pool = JSON.parse(await read("pool_state"));
  out.products = JSON.parse(await read("list_products"));
  out.policies = JSON.parse(await read("list_policies"));
  await save();
}

if (MODE === "production") {
  out.constructorArgs = { settle_delay_days: 2 };
  await deploy("rainshield.py", [2], "deploy RainShield v2 (settle delay 2 d)");
  console.log("Production contract:", CONTRACT);
  // name, lat_e4, lon_e4, min_days, max_days, max_mm_per_day, premium_bps, max_exposure_wei
  await write("add_product #1 Yogyakarta rice (7-31 d, <= 6 mm/day, premium 12 %, cap 6 GEN)", "add_product", ["Yogyakarta rice", -78000, 1103600, 7, 31, 6, 1200, 6n * GEN]);
  await write("add_product #2 Central Lombok maize (14-62 d, <= 5 mm/day, premium 10 %, cap 6 GEN)", "add_product", ["Central Lombok maize", -87000, 1162700, 14, 62, 5, 1000, 6n * GEN]);
  await write("add_product #3 Kupang (NTT) dryland (14-92 d, <= 4 mm/day, premium 8 %, cap 6 GEN)", "add_product", ["Kupang (NTT) dryland", -101800, 1236100, 14, 92, 4, 800, 6n * GEN]);
  await write("deposit 10 GEN", "deposit", [], 10n * GEN);
  await buy("buy_policy #1 Yogyakarta rice 2026-12-01..2026-12-14, < 60 mm, 2 GEN insured", 1, "2026-12-01", "2026-12-14", 60, 2n * GEN);
  await buy("buy_policy #2 Central Lombok maize 2026-12-01..2026-12-14, < 60 mm, 3 GEN insured", 2, "2026-12-01", "2026-12-14", 60, 3n * GEN);
  await buy("buy_policy #3 Kupang dryland 2026-12-01..2026-12-31, < 120 mm, 2 GEN insured", 3, "2026-12-01", "2026-12-31", 120, 2n * GEN);
  await write("REJECTED: one-day policy with a 5,000 mm threshold (product #1, 2026-12-01..2026-12-01)", "buy_policy", [1, "2026-12-01", "2026-12-01", 5000, 2n * GEN], 0n, true);
  await snapshot();
} else {
  out.constructorArgs = { settle_delay_days: 0, clock_offset_days: 150 };
  await deploy("rainshield_testclock.py", [0, 150], "deploy TEST INSTANCE (settle delay 0 d, clock offset 150 d)");
  console.log("Test instance:", CONTRACT);
  await write("add_product #1 Kupang (NTT) dryland (7-31 d, <= 3 mm/day, premium 10 %, cap 10 GEN)", "add_product", ["Kupang (NTT) dryland", -101800, 1236100, 7, 31, 3, 1000, 10n * GEN]);
  await write("add_product #2 Bogor (7-31 d, <= 6 mm/day, premium 12 %, cap 10 GEN)", "add_product", ["Bogor", -66000, 1068000, 7, 31, 6, 1200, 10n * GEN]);
  await write("deposit 10 GEN", "deposit", [], 10n * GEN);
  console.log("  clock offset:", String(await read("get_clock_offset_days")), "days");
  // The farmer is a throwaway account (key in memory only), so each payout
  // goes to an account that is NOT the sender of the settling transaction.
  const farmerAccount = createAccount(generatePrivateKey());
  const farmer = createClient({ chain: studionet, endpoint: RPC_URL, account: farmerAccount });
  if (!out.farmer) { out.farmer = farmerAccount.address; await fund(out.farmer); await save(); }
  else if (!done("buy_policy #4 Bogor 2026-11-10..2026-11-16, < 30 mm, 1 GEN")?.execution) {
    throw new Error("an earlier run stopped while the throwaway farmer was buying; its key is gone, start a fresh test instance");
  }
  console.log("  farmer (throwaway):", out.farmer);
  await buy("buy_policy #1 Kupang 2026-08-01..2026-08-14, < 20 mm, 2 GEN (will be past the 60-day grace period)", 1, "2026-08-01", "2026-08-14", 20, 2n * GEN, farmer);
  await buy("buy_policy #2 Kupang 2026-10-05..2026-10-18, < 30 mm, 2 GEN", 1, "2026-10-05", "2026-10-18", 30, 2n * GEN, farmer);
  await buy("buy_policy #3 Bogor 2026-11-01..2026-11-14, < 30 mm, 2 GEN", 2, "2026-11-01", "2026-11-14", 30, 2n * GEN, farmer);
  await buy("buy_policy #4 Bogor 2026-11-10..2026-11-16, < 30 mm, 1 GEN", 2, "2026-11-10", "2026-11-16", 30, 1n * GEN, farmer);
  await write("REJECTED: one-day policy with a 5,000 mm threshold (product #1, 2026-08-01..2026-08-01)", "buy_policy", [1, "2026-08-01", "2026-08-01", 5000, 2n * GEN], 0n, true);
  // Final-day case: put the contract's date on policy #4's final covered day.
  const realToday = Math.floor(Date.now() / 86400000);
  const finalDay = Math.floor(Date.parse("2026-11-16T00:00:00Z") / 86400000);
  const offsetFinal = Number(process.env.FINAL_DAY_OFFSET || (realToday - finalDay));
  if (!done("set_clock_offset_days (contract date = 2026-11-16, final covered day of policy #4)")) out.finalDayOffset = offsetFinal;
  await write("set_clock_offset_days (contract date = 2026-11-16, final covered day of policy #4)", "set_clock_offset_days", [out.finalDayOffset]);
  await write("REJECTED: settle #4 on its final covered day (settle delay 0)", "settle", [4], 0n, true);
  await write("set_clock_offset_days 0 (clock restored to the real date)", "set_clock_offset_days", [0]);
  out.clockOffsetDays = Number(await read("get_clock_offset_days"));
  if (out.clockOffsetDays !== 0) throw new Error("clock not restored");
  await paying("expire #1 (more than 60 days after its window; valid data, payable)", "expire", [1], { payee: out.farmer, amount: 2n * GEN });
  await paying("settle #2", "settle", [2], { payee: out.farmer, amount: 2n * GEN });
  await write("settle #3", "settle", [3]);
  await write("settle #4 (after its window finished)", "settle", [4]);
  await snapshot();
}
console.log(JSON.stringify({ pool: out.pool, policies: out.policies?.map((p) => ({ id: p.id, status: p.status, mm_x100: p.observed_mm_x100 })) }, null, 2));
console.log("Wrote", path.basename(FILE));
