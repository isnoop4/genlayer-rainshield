// Seed / interact with a deployed RainShield contract on studionet.
// Usage:
//   CONTRACT=0x... PRIVATE_KEY=0x<testnet key> node deploy/interact.mjs <action>
//
// Actions:
//   seed            deposit DEPOSIT_GEN (default 10) as underwriter, then buy
//                   the demo policies from data/policies.json whose window
//                   starts after today (UTC)
//   deposit         deposit DEPOSIT_GEN (default 10) into the pool
//   buy             buy one policy from env: LAT_E4 LON_E4 START END
//                   THRESHOLD_MM INSURED_GEN
//   settle          settle POLICY_ID (the contract fetches Open-Meteo itself)
//   state           read-only: pool state + all policies (default action)
//
// PRIVATE_KEY and CONTRACT are read from the environment only. The key is
// never printed or written anywhere by this script. Use a testnet-only key.
// Every write appends its public tx hash to deployment.json.
import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const RPC_URL = process.env.RPC_URL || "https://studio.genlayer.com/api";
const CONTRACT = (process.env.CONTRACT || "").trim();
const PRIVATE_KEY = (process.env.PRIVATE_KEY || "").trim();
const action = process.argv[2] || "state";
if (!/^0x[0-9a-fA-F]{40}$/.test(CONTRACT)) { console.error("CONTRACT env must be a 0x address"); process.exit(2); }
const READ_ONLY = action === "state" && !PRIVATE_KEY; // "state" needs no key
if (!READ_ONLY && !/^0x[0-9a-fA-F]{64}$/.test(PRIVATE_KEY)) { console.error("PRIVATE_KEY env must be 0x + 64 hex (testnet-only key)"); process.exit(2); }

const { createAccount, createClient } = await import("genlayer-js");
const { studionet } = await import("genlayer-js/chains");
const { TransactionStatus } = await import("genlayer-js/types");

const account = READ_ONLY ? null : createAccount(PRIVATE_KEY);
console.log("Account:", account ? account.address : "(none, read-only)");
const client = account ? createClient({ chain: studionet, endpoint: RPC_URL, account }) : createClient({ chain: studionet, endpoint: RPC_URL });
const GEN = 10n ** 18n;
const steps = {};

// "1.5" GEN -> wei, without floats
function genToWei(text) {
  const [whole, frac = ""] = String(text).trim().split(".");
  if (!/^\d+$/.test(whole || "0") || !/^\d*$/.test(frac) || frac.length > 18) throw new Error(`bad GEN amount: ${text}`);
  return BigInt(whole || "0") * GEN + BigInt((frac + "0".repeat(18)).slice(0, 18));
}

async function write(label, functionName, args, value = 0n) {
  // Studionet charges protocol fees (Consensus v0.6): every write carries a fee
  // deposit; unused budget is refunded at finalization. Ask Studio to simulate
  // this exact call, and fall back to the policy default estimate.
  let est;
  try {
    est = await client.estimateTransactionFeesForWrite({ address: CONTRACT, functionName, args, value });
  } catch (e) {
    console.log(`  (fee simulation unavailable for ${label}: ${String(e.message).slice(0, 120)}; using the default estimate)`);
    est = await client.estimateTransactionFees();
  }
  const fees = { distribution: est.distribution, feeValue: est.feeValue };
  if (est.messageAllocations) fees.messageAllocations = est.messageAllocations;
  const hash = await client.writeContract({ address: CONTRACT, functionName, args, value, fees });
  console.log(`  ${label}: ${hash}`);
  let finalized = true;
  try {
    await client.waitForTransactionReceipt({ hash, status: TransactionStatus.FINALIZED, retries: 120, interval: 5000 });
    const t = await client.getTransaction({ hash });
    console.log(`  ${label} FINALIZED (${t.result_name || "?"}, ${t.txExecutionResultName || "?"})`);
    steps[label] = { result: t.result_name, execution: t.txExecutionResultName };
  } catch (e) {
    finalized = false;
    console.log(`  ${label} wait timed out: ${e.message}`);
  }
  steps[label] = { ...(steps[label] || {}), tx: hash, finalized };
  return hash;
}

const read = (functionName, args = []) => client.readContract({ address: CONTRACT, functionName, args });

async function deposit() {
  const amount = genToWei(process.env.DEPOSIT_GEN || "10");
  await write(`deposit ${process.env.DEPOSIT_GEN || "10"} GEN`, "deposit", [], amount);
}

async function buy(p) {
  const insured = genToWei(p.insured_gen);
  const premium = BigInt(await read("quote_premium", [insured]));
  await write(`buy_policy ${p.name || ""} (${p.start_date}..${p.end_date}, < ${p.threshold_mm} mm)`.replace("  ", " "),
    "buy_policy", [p.lat_e4, p.lon_e4, p.start_date, p.end_date, p.threshold_mm, insured], premium);
}

if (action === "deposit") {
  await deposit();
} else if (action === "seed") {
  await deposit();
  const today = new Date().toISOString().slice(0, 10);
  const policies = JSON.parse(await readFile(path.join(ROOT, "data", "policies.json"), "utf-8"));
  for (const p of policies) {
    if (p.start_date <= today) { console.log(`  skip ${p.name}: window starts ${p.start_date}, not after ${today}`); continue; }
    await buy(p);
  }
} else if (action === "buy") {
  const e = process.env;
  for (const k of ["LAT_E4", "LON_E4", "START", "END", "THRESHOLD_MM", "INSURED_GEN"]) {
    if (!e[k]) { console.error(`buy needs env ${k}`); process.exit(2); }
  }
  await buy({ lat_e4: Number(e.LAT_E4), lon_e4: Number(e.LON_E4), start_date: e.START, end_date: e.END,
    threshold_mm: Number(e.THRESHOLD_MM), insured_gen: e.INSURED_GEN });
} else if (action === "settle") {
  const id = Number(process.env.POLICY_ID);
  if (!Number.isInteger(id) || id < 1) { console.error("settle needs env POLICY_ID"); process.exit(2); }
  console.log("  rainfall URL:", await read("rainfall_url", [id]));
  await write(`settle #${id}`, "settle", [id]);
} else if (action !== "state") {
  console.error(`unknown action: ${action}`); process.exit(2);
}

const reads = {
  pool: JSON.parse(await read("pool_state")),
  policies: JSON.parse(await read("list_policies")),
};
if (account) reads.myShares = String(await read("shares_of", [account.address]));
console.log("Reads:", JSON.stringify(reads, null, 2));

if (Object.keys(steps).length > 0) {
  const file = path.join(ROOT, "deployment.json");
  let existing = {};
  try { existing = JSON.parse(await readFile(file, "utf-8")); } catch { /* no deployment.json yet */ }
  const merged = {
    network: "studionet", chainId: 61999, rpc: RPC_URL, contractAddress: CONTRACT,
    explorer: `https://explorer-studio.genlayer.com/address/${CONTRACT}`,
    ...existing,
    steps: { ...(existing.steps || {}), ...steps },
    reads,
  };
  await writeFile(file, JSON.stringify(merged, null, 2));
  console.log("Updated deployment.json");
}
