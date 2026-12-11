// Keep the first full copy of each excerpt or body in the model's view. The
// search rank and source ID still appear in every response that returned it.
export function compactRepeatedEvidence(messages) {
  const toolNames = new Map();
  const seen = new Map();
  return messages.map(message => {
    if (message.role === 'assistant') {
      for (const call of message.tool_calls ?? []) toolNames.set(call.id, call.function.name);
      return message;
    }
    if (message.role !== 'tool') return message;
    const tool = toolNames.get(message.tool_call_id);
    if (tool !== 'search' && tool !== 'get_document') return message;
    let value;
    try { value = JSON.parse(message.content); } catch { return message; }
    if (tool === 'search' ? !Array.isArray(value) : !value || Array.isArray(value)) return message;
    const field = tool === 'search' ? 'snippet' : 'text';
    const documents = tool === 'search' ? value : [value];
    let changed = false;
    const projected = documents.map(document => {
      const { docid, [field]: excerpt, ...attributes } = document ?? {};
      if (typeof docid !== 'string' || typeof excerpt !== 'string') return document;
      const key = JSON.stringify([docid, excerpt]);
      const origin = seen.get(key);
      if (origin === undefined || excerpt.length < 160) {
        seen.set(key, field);
        return document;
      }
      changed = true;
      return { docid, ...attributes, same_text_as_earlier: origin };
    });
    if (!changed) return message;
    return { ...message, content: JSON.stringify(tool === 'search' ? projected : projected[0]) };
  });
}
