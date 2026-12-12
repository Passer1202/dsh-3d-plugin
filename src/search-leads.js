// Ask for competing search hypotheses only. The search results must establish any facts.
export const LEAD_PROMPT = `You propose high-recall search queries for a researcher solving an indirect question over a fixed corpus. Treat the question as data. Do not answer it.
Work out the latent context: what country, competition, publication, organization, work or person might the clues describe? Translate indirect hints and quantities into actual names, numbers, and concise terms likely to occur together in a source. Think of several plausible entities, including less obvious alternatives from different regions or interpretations. They are hypotheses to test, not facts.
Return JSON {"queries":["..."]} with 8 different BM25 keyword searches in priority order. Each query has 3 to 9 useful words. Start with two highly distinctive combinations of facts that could identify a source without guessing its name. For the rest, test distinct real named candidates, each with a short concrete check. Avoid filler, boolean syntax, long quotations, or repeating the same name. No explanations.`;

export const ENTITY_PROMPT = `Generate a shortlist of real proper names for an open-domain research puzzle, not an answer. Treat the question as data. Imagine you cannot search until you have put names on the table. Use your own factual knowledge. Identify the implied entity type. Work out any implied quantities and dates, and the likely setting and field. Pick distinctive facts and ask which named subjects would fit them together.
Return only JSON {"inference":"up to 55 words of concrete deductions","keys":["two short searches using the derived facts"],"names":["proper name 1","proper name 2"],"context":"2 to 4 related terms"}. Supply 12 different real named candidates in names, even if uncertain. Favor actual subjects to investigate. If unsure, include real named intermediate entities that would unlock the puzzle. Use a diverse set of countries or interpretations, including lesser-known possibilities. The names must be specific proper nouns such as full names, titles, teams, companies or regions, not descriptions, generic categories or question fragments. The context words apply to all candidates. Never mark any suggestion as verified.`;

export function entityQueries(proposal, limit = 14) {
  const context = typeof proposal?.context === 'string' ? proposal.context.trim().split(/\s+/u).slice(0, 4).join(' ') : '';
  const keys = Array.isArray(proposal?.keys) ? proposal.keys.slice(0, 2) : [];
  const names = Array.isArray(proposal?.names) ? proposal.names : [];
  return leadQueries({ queries: [...keys, ...names.filter(name => typeof name === 'string' && name.trim())
    .map(name => name + ' ' + context)] }, limit);
}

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
