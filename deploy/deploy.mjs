// Deploy RainShield to GenLayer studionet (chain 61999).
// Usage:
//   PRIVATE_KEY=0x<testnet key> node deploy/deploy.mjs
// Optional env: PREMIUM_BPS (default 1000 = 10 %), SETTLE_DELAY_DAYS
// (default 2; use 5 for production so the archive values are final),
// RPC_URL.
// PRIVATE_KEY is read from the environment only. It is never printed or
// written anywhere by this script. Use a testnet-only key.
// Output: deployment.json in the repo root (public addresses + tx hashes).
import { readFile, writeFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const RPC_URL = process.env.RPC_URL || "https://studio.genlayer.com/api";
const PRIVATE_KEY = (process.env.PRIVATE_KEY || "").trim();
const PREMIUM_BPS = Number(process.env.PREMIUM_BPS || 1000);
const SETTLE_DELAY_DAYS = Number(process.env.SETTLE_DELAY_DAYS || 2);
if (!/^0x[0-9a-fA-F]{64}$/.test(PRIVATE_KEY)) {
  console.error("PRIVATE_KEY env must be 0x + 64 hex (testnet-only key).");
  process.exit(2);
}
if (!Number.isInteger(PREMIUM_BPS) || PREMIUM_BPS < 1 || PREMIUM_BPS > 5000) {
  console.error("PREMIUM_BPS must be an integer 1-5000."); process.exit(2);
}
if (!Number.isInteger(SETTLE_DELAY_DAYS) || SETTLE_DELAY_DAYS < 0 || SETTLE_DELAY_DAYS > 30) {
  console.error("SETTLE_DELAY_DAYS must be an integer 0-30."); process.exit(2);
}

const { createAccount, createClient } = await import("genlayer-js");
const { studionet } = await import("genlayer-js/chains");
const { TransactionStatus } = await import("genlayer-js/types");

const account = createAccount(PRIVATE_KEY);
console.log("Deployer:", account.address);
const client = createClient({ chain: studionet, endpoint: RPC_URL, account });

const code = await readFile(path.join(ROOT, "contracts", "rainshield.py"), "utf-8");
console.log(`Deploying rainshield.py (premium_bps=${PREMIUM_BPS}, settle_delay_days=${SETTLE_DELAY_DAYS}) …`);
const deployTx = await client.deployContract({ code, args: [PREMIUM_BPS, SETTLE_DELAY_DAYS] });
console.log("deploy tx:", deployTx);
try {
  await client.waitForTransactionReceipt({
    hash: deployTx, status: TransactionStatus.FINALIZED, retries: 90, interval: 5000,
  });
  console.log("deploy FINALIZED");
} catch (e) {
  console.log("deploy wait timed out (tx may still finalize):", e.message);
}

// genlayer-js deployContract returns the deploy tx hash, and the receipt it
// returns has no contractAddress on studionet. The Intelligent Contract
// address is the tx's `to`, so resolve it from the raw RPC receipt.
const raw = await fetch(RPC_URL, {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ jsonrpc: "2.0", method: "eth_getTransactionReceipt", params: [deployTx], id: 1 }),
}).then((r) => r.json());
const contract = raw?.result?.to;
if (!/^0x[0-9a-fA-F]{40}$/.test(contract || "")) {
  throw new Error("could not resolve contract address from deploy receipt");
}

const out = {
  network: "studionet", chainId: 61999, rpc: RPC_URL,
  contractAddress: contract,
  explorer: `https://explorer-studio.genlayer.com/address/${contract}`,
  deployer: account.address,
  deployTx,
  constructorArgs: { premium_bps: PREMIUM_BPS, settle_delay_days: SETTLE_DELAY_DAYS },
  steps: {},
};
await writeFile(path.join(ROOT, "deployment.json"), JSON.stringify(out, null, 2));
console.log("Contract:", contract);
console.log("Wrote deployment.json");
