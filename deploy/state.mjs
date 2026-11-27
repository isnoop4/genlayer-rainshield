// Read-only state of a RainShield v2 contract. No key needed.
// Usage: node deploy/state.mjs [0x<contract>]   (default: deployment.json)
import { readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const { createAccount, createClient, generatePrivateKey } = await import("genlayer-js");
const { studionet } = await import("genlayer-js/chains");
const address = process.argv[2] || JSON.parse(await readFile(path.join(ROOT, "deployment.json"), "utf-8")).contractAddress;
// Throwaway in-memory account: reads need a caller address, nothing is sent.
const client = createClient({ chain: studionet, endpoint: process.env.RPC_URL || "https://studio.genlayer.com/api", account: createAccount(generatePrivateKey()) });
const read = (functionName, args = []) => client.readContract({ address, functionName, args });
const out = { contract: address, pool: JSON.parse(await read("pool_state")), products: JSON.parse(await read("list_products")), policies: JSON.parse(await read("list_policies")) };
try { out.clock_offset_days = Number(await read("get_clock_offset_days")); } catch { /* production contract has no test clock */ }
console.log(JSON.stringify(out, null, 2));
