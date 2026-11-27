// Settle-path test on a SEPARATE test instance (contracts/rainshield_testclock.py).
// The production contract is not touched. The test instance has an owner-set
// clock offset: policies are bought for real past windows while the clock is
// moved back, then the clock is restored and both policies are settled against
// real Open-Meteo archive rainfall.
//
// Usage: PRIVATE_KEY=0x<testnet key> node deploy/testclock.mjs
// Optional: CONTRACT=0x... to reuse an existing test instance (skips deploy).
// The key is read from the environment only and never printed or written.
import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const RPC_URL = process.env.RPC_URL || "https://studio.genlayer.com/api";
const PRIVATE_KEY = (process.env.PRIVATE_KEY || "").trim();
if (!/^0x[0-9a-fA-F]{64}$/.test(PRIVATE_KEY)) { console.error("PRIVATE_KEY env must be 0x + 64 hex (testnet-only key)"); process.exit(2); }

const { createAccount, createClient } = await import("genlayer-js");
const { studionet } = await import("genlayer-js/chains");
const { TransactionStatus } = await import("genlayer-js/types");
const account = createAccount(PRIVATE_KEY);
const client = createClient({ chain: studionet, endpoint: RPC_URL, account });
const GEN = 10n ** 18n;
const OFFSET_DAYS = 60;
const POLICIES = [
  { name: "Kupang (NTT), dry fortnight", lat_e4: -101800, lon_e4: 1236100, start: "2026-10-05", end: "2026-10-18", threshold_mm: 30, insured: 2n * GEN },
  { name: "Bogor, wet fortnight", lat_e4: -66000, lon_e4: 1068000, start: "2026-11-01", end: "2026-11-14", threshold_mm: 30, insured: 2n * GEN },
];
const out = { network: "studionet", note: "TEST INSTANCE with an owner-set clock offset; not the production contract", deployer: account.address, steps: [] };
let CONTRACT = (process.env.CONTRACT || "").trim();

async function wait(label, hash) {
  let status = "TIMEOUT";
  try {
    await client.waitForTransactionReceipt({ hash, status: TransactionStatus.FINALIZED, retries: 150, interval: 5000 });
    status = "FINALIZED";
  } catch (e) { console.log(`  ${label} wait: ${String(e.message).slice(0, 160)}`); }
  let t = {};
  try { t = await client.getTransaction({ hash }); } catch { /* keep going */ }
  const step = { label, tx: hash, status: t.statusName || status, result: t.result_name, execution: t.txExecutionResultName };
  out.steps.push(step);
  if (label.startsWith("deploy")) return t;
  if (step.execution && step.execution !== "FINISHED_WITH_RETURN") { await save(); throw new Error(`${label} failed: ${step.execution}`); }
  console.log(`  ${label}: ${hash} ${step.status} ${step.result || ""} ${step.execution || ""}`);
  return t;
}
async function write(label, functionName, args, value = 0n) {
  let est;
  try { est = await client.estimateTransactionFeesForWrite({ address: CONTRACT, functionName, args, value }); }
  catch { est = await client.estimateTransactionFees(); }
  const fees = { distribution: est.distribution, feeValue: est.feeValue };
  if (est.messageAllocations) fees.messageAllocations = est.messageAllocations;
  const hash = await client.writeContract({ address: CONTRACT, functionName, args, value, fees });
  return wait(label, hash);
}
const read = (functionName, args = []) => client.readContract({ address: CONTRACT, functionName, args });
const save = () => writeFile(path.join(ROOT, "testclock-results.json"), JSON.stringify(out, null, 2) + "\n");

if (!CONTRACT) {
  const code = await readFile(path.join(ROOT, "contracts", "rainshield_testclock.py"), "utf-8");
  const est = await client.estimateTransactionFees();
  const hash = await client.deployContract({ code, args: [1000, 2, OFFSET_DAYS], fees: { distribution: est.distribution, feeValue: est.feeValue } });
  const t = await wait("deploy test instance (premium 10%, settle delay 2 d, clock offset 60 d)", hash);
  if (t?.txExecutionResultName !== "FINISHED_WITH_RETURN") { await save(); throw new Error("deploy did not execute cleanly: " + t?.txExecutionResultName); }
  CONTRACT = t?.to_address || t?.recipient;
  if (!/^0x[0-9a-fA-F]{40}$/.test(CONTRACT || "")) throw new Error("could not resolve the test contract address");
  out.deployTx = hash;
}
out.contractAddress = CONTRACT;
console.log("Test instance:", CONTRACT);
await save();

const only = (process.env.STEPS || "fund,buy,clock,settle").split(",");
if (only.includes("fund")) await write("deposit 10 GEN", "deposit", [], 10n * GEN);
if (only.includes("buy")) {
  console.log("  clock offset:", String(await read("get_clock_offset_days")), "days");
  for (const p of POLICIES) {
    const premium = BigInt(await read("quote_premium", [p.insured]));
    await write(`buy_policy ${p.name} (${p.start}..${p.end}, < ${p.threshold_mm} mm)`, "buy_policy",
      [p.lat_e4, p.lon_e4, p.start, p.end, p.threshold_mm, p.insured], premium);
  }
}
await save();
if (only.includes("clock")) await write("set_clock_offset_days 0 (clock restored to the real date)", "set_clock_offset_days", [0]);
if (only.includes("settle")) {
  const n = JSON.parse(await read("list_policies")).length;
  for (let id = 1; id <= n; id++) {
    console.log("  rainfall URL:", await read("rainfall_url", [id]));
    await write(`settle #${id}`, "settle", [id]);
  }
}
out.clockOffsetDays = Number(await read("get_clock_offset_days"));
out.pool = JSON.parse(await read("pool_state"));
out.policies = JSON.parse(await read("list_policies"));
await save();
console.log(JSON.stringify({ pool: out.pool, policies: out.policies }, null, 2));
console.log("Wrote testclock-results.json");
