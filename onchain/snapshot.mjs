// Read-only: dump every runtime constant, and the scalar storage items named on the command line, at ONE finalized block.
// Usage: node snapshot.mjs <rpc-url> [Pallet.Item ...] > snapshot.json
import { ApiPromise, HttpProvider } from "@polkadot/api";
const [url, ...storage] = process.argv.slice(2);
if (!url) { console.error("usage: node snapshot.mjs <rpc-url> [Pallet.Item ...]"); process.exit(2); }
const api = await ApiPromise.create({ provider: new HttpProvider(url, {}, 30000), noInitWarn: true });
const hash = await api.rpc.chain.getFinalizedHead();
const at = await api.at(hash); // metadata and runtime version of that block, not of the head
const camel = (s) => s[0].toLowerCase() + s.slice(1);
const out = {
  block: (await api.rpc.chain.getHeader(hash)).number.toNumber(), hash: hash.toHex(), genesis: api.genesisHash.toHex(),
  spec_name: at.runtimeVersion.specName.toString(), spec_version: at.runtimeVersion.specVersion.toNumber(), constants: {}, storage: {},
};
for (const p of Object.keys(at.consts)) for (const [k, v] of Object.entries(at.consts[p])) out.constants[`${p}.${k}`.toLowerCase()] = v.toString();
for (const s of storage) {
  const [p, k] = s.split(".").map(camel);
  const q = at.query[p]?.[k];
  if (!q || q.meta.type.isMap) continue; // absent or not a scalar: the comparison reports it
  out.storage[s.toLowerCase()] = (await q()).toString();
}
console.log(JSON.stringify(out));
process.exit(0);
