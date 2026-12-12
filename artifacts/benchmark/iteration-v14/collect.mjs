// Save local tool returns for offline ranking experiments. Never accesses labels or provider credentials.
import { readFile, mkdir, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { splitQueries } from '../../../src/secondary-search.js';
import { retrievalBridge, verifyRetrieval } from '../../../evaluation/run.mjs';
const root = new URL('.', import.meta.url);
const read = path => readFile(new URL(path,root), 'utf8');
const config = JSON.parse(await read('../../../evaluation/config.json'));
const retrieval = retrievalBridge(config.retrieval.baseUrl);
await verifyRetrieval(retrieval, config);
const path = '../iteration-v13/balanced/';
const ids = JSON.parse(await read(path + 'protocol.json')).cohorts.development;
const dir = new URL('private-cache/',root);
await mkdir(dir,{recursive:true, mode:0o700});
let count = 0;
const pending = new Map();
const hash = query => createHash('sha256').update(query).digest('hex');
for (const id of ids) {
  const events = (await read(path+'runs/traces/'+id+'-C-1.jsonl')).trim().split('\n').map(s=>JSON.parse(s));
  for (const query of splitQueries(events)) pending.set(hash(query), query);
}
const entries = [...pending.entries()];
async function worker() {
  while (entries.length) {
    const [key, query] = entries.shift();
    const file = new URL(key+'.json', dir);
    try {
      const saved = JSON.parse(await readFile(file,'utf8'));
      if (saved.query !== query || saved.index !== config.upstream.indexRevision || saved.docs.length !== config.retrieval.k)
        throw new Error('Cached query mismatch');
    } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      const docs = await retrieval.search(query);
      await writeFile(file,JSON.stringify({query,index:config.upstream.indexRevision,docs}),{flag:'wx',mode:0o600});
    }
    if (++count%25===0) console.log(count, 'of',pending.size);
  }
}
await Promise.all(Array.from({length:4},worker));
console.log('Finished',count);
