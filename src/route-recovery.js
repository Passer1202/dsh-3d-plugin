const WINDOW = 12;

const terms = value => String(value ?? '').normalize('NFKC').toLowerCase().match(/[\p{L}\p{N}]+/gu) ?? [];
export const searchKey = value => [...new Set(terms(value))].sort().join(' ');

export function trackRetrieval() {
  const seen = new Set();
  const bodies = new Set();
  const recent = [];
  const queries = new Set();
  const attempts = [];
  let newBodyStep = 0;
  return {
    seen,
    queries,
    attempts,
    record(event, step) {
      if (event.type !== 'tool' || event.error) return;
      const documents = event.documents ?? [];
      if (event.source === 'pivot' && Array.isArray(event.result)) {
        for (const hit of event.result) seen.add(hit.docid);
      }
      if (event.tool === 'search') {
        const query = event.arguments?.query;
        if (typeof query === 'string') {
          queries.add(searchKey(query));
          attempts.push(query);
        }
        if (event.source !== 'pivot') {
          recent.push({ step, repeated: documents.every(({ id }) => seen.has(id)) });
          if (recent.length > WINDOW) recent.shift();
        }
      } else if (event.tool === 'get_document' && documents.some(({ id }) => !bodies.has(id))) {
        newBodyStep = step;
        for (const { id } of documents) bodies.add(id);
      }
      for (const { id } of documents) seen.add(id);
    },
    stalledSince(step) {
      return recent.length === WINDOW && recent[0].step >= step && newBodyStep < recent[0].step
        && new Set(recent.map(call => call.step)).size >= 4
        && recent.filter(call => call.repeated).length >= 8;
    },
  };
}

export function newRoute(plan, question, passages, attempted) {
  if (plan?.status !== 'change' || typeof plan.focus !== 'string' || typeof plan.anchor !== 'string') return null;
  const focus = plan.focus.trim().slice(0, 250);
  const anchor = plan.anchor.trim();
  if (!focus || anchor.length > 100 || terms(anchor).length < 2 || !question.toLowerCase().includes(anchor.toLowerCase())) return null;
  const query = typeof plan.query === 'string' ? plan.query.trim().slice(0, 200) : '';
  const key = searchKey(query);
  if (!key || attempted.has(key) || !terms(anchor).every(term => terms(query).includes(term))) return null;
  const evidence = (Array.isArray(plan.evidence) ? plan.evidence : []).slice(0, 4).flatMap(item => {
    const source = passages.find(passage => passage.ref === item?.ref);
    const quote = typeof item?.quote === 'string' ? item.quote.trim() : '';
    return source && quote.length >= 16 && quote.length <= 420 && source.text.includes(quote)
      ? [{ docid: source.id, quote }] : [];
  });
  return { focus, anchor, query, evidence };
}

export function messagesFromNewRoute(messages, marker, question) {
  const cut = messages.findIndex(message => message.role === 'user' && message.content === marker);
  if (cut < 0) return messages;
  return [
    ...messages.slice(0, cut).filter(message =>
      message.role === 'system' || message.role === 'developer' || (message.role === 'user' && message.content === question)),
    ...messages.slice(cut),
  ];
}
