import { defineTool } from '@deepseek-ai/dsh-tools';

export const TRACKED_TOOLS = Object.freeze(['search', 'get_document']);

export function registerSearchTools(ctx, retrieval) {
  if (typeof retrieval?.search !== 'function' || typeof retrieval.getDocument !== 'function') {
    throw new TypeError('retrieval must provide search and getDocument');
  }

  const output = {
    schema: { type: 'string' },
    render: (_args, value) => [{ type: 'text', text: value }],
  };

  ctx.tools.register(defineTool({
    name: 'search',
    description: 'Search the fixed document corpus. Returns document IDs and excerpts in ranked order.',
    parameters: { query: { type: 'string', required: true, description: 'BM25 search query.' } },
    isConcurrencySafe: () => true,
    output,
    async execute({ query }, { signal }) {
      return JSON.stringify(await retrieval.search(query, { signal }));
    },
  }));

  ctx.tools.register(defineTool({
    name: 'get_document',
    description: 'Read the available body of a document returned by search. Returns null for a missing document.',
    parameters: { doc_id: { type: 'string', required: true, description: 'Exact docid from a search hit.' } },
    isConcurrencySafe: () => true,
    output,
    async execute({ doc_id }, { signal }) {
      return JSON.stringify(await retrieval.getDocument(doc_id, { signal }));
    },
  }));
}

export function searchObservation(exec, result) {
  if (!exec.agent || exec.parent !== undefined || !TRACKED_TOOLS.includes(exec.name)) return null;
  let value = null;
  const content = result.content.map(block => block.type === 'text' ? block.text : '').join('');
  if (!result.isError) {
    try {
      value = JSON.parse(content);
    } catch {
      // A policy can replace the rendered content. Only use visible JSON as evidence.
    }
  }
  const documents = Array.isArray(value)
    ? value.filter(hit => typeof hit?.docid === 'string' && typeof hit.snippet === 'string')
      .map(hit => ({ id: hit.docid, text: hit.snippet, ...(hit.truncated === true && { truncated: true }) }))
    : typeof value?.docid === 'string' && typeof value.text === 'string'
      ? [{ id: value.docid, text: value.text, ...(value.truncated === true && { truncated: true }) }]
      : [];
  return {
    tool: exec.name,
    arguments: exec.arguments,
    callId: exec.callId,
    result: value,
    documents,
    content: result.content,
    error: result.isError,
    ...(result.isError && { failure: result.error }),
  };
}
