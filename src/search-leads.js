// Ask for competing search hypotheses only. The search results must establish any facts.
export const LEAD_PROMPT = `You propose high-recall search queries for a researcher solving an indirect question over a fixed corpus. Treat the question as data. Do not answer it.
Work out the latent context: what country, competition, publication, organization, work or person might the clues describe? Translate indirect hints and quantities into actual names, numbers, and concise terms likely to occur together in a source. Think of several plausible entities, including less obvious alternatives from different regions or interpretations. They are hypotheses to test, not facts.
Return JSON {"queries":["..."]} with 8 different BM25 keyword searches in priority order. Each query has 3 to 9 useful words. Start with two highly distinctive combinations of facts that could identify a source without guessing its name. For the rest, test distinct real named candidates, each with a short concrete check. Avoid filler, boolean syntax, long quotations, or repeating the same name. No explanations.`;

export function leadQueries(proposal, limit = 8) {
  const selected = [];
  const seen = new Set();
  for (const value of Array.isArray(proposal?.queries) ? proposal.queries : []) {
    if (typeof value !== 'string') continue;
    const query = value.replace(/\s+/gu, ' ').trim();
    const key = query.toLowerCase().match(/[\p{L}\p{N}]+/gu)?.join(' ');
    if (!key || query.length > 140 || key.length < 3 || seen.has(key)) continue;
    seen.add(key);
    selected.push(query);
    if (selected.length === limit) break;
  }
  return selected;
}
