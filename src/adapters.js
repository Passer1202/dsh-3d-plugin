// Pluggable ToolObservation and deterministic post-execute compression adapters
// for DeepSeek Harness (supports both Deep Search retrieval tools and Coding Agent tools).

import { createHash } from 'node:crypto';
import { extractPassagesV2, PASSAGE_GAP } from './passage-extract.js';
import { searchObservation } from './search-tools.js';

const sha256 = text => createHash('sha256').update(text).digest('hex');

/**
 * Retrieval adapter for BrowseComp-Plus (`search` and `get_document`).
 * Performs prefix-stable, reversible post-execute compression directly inside the DSH plugin.
 */
export function createRetrievalAdapter({ compress = true } = {}) {
  const TRACKED = new Set(['search', 'get_document']);

  return {
    name: 'retrieval',
    match: toolName => TRACKED.has(toolName),

    createState(question) {
      return {
        question,
        decision: 0,
        queriesByDocId: new Map(), // docid -> Set<string> (multi-query aggregation)
        seenSnippets: new Map(),   // docid -> Set<string>
        readBodies: new Set(),     // docid first-read tracker
        completeBodies: new Map(), // docid -> raw complete JSON string
      };
    },

    observe(exec, result) {
      return searchObservation(exec, result);
    },

    compress(exec, result, state) {
      if (!compress || result.isError) return null;
      const rawText = result.content.map(b => (b.type === 'text' ? b.text : '')).join('');
      let value;
      try {
        value = JSON.parse(rawText);
      } catch {
        return null;
      }

      if (exec.name === 'get_document') {
        const docId = exec.arguments?.doc_id;
        if (!value || typeof value.text !== 'string' || typeof value.docid !== 'string' || value.docid !== docId) {
          return null;
        }
        if (state.readBodies.has(value.docid)) {
          // 3rd+ identical read -> compact reference.
          if (state.completeBodies.get(value.docid) === rawText) {
            return JSON.stringify({ docid: value.docid, same_body: true });
          }
          // 2nd read -> reversible full text up to tool limit.
          state.completeBodies.set(value.docid, rawText);
          return null;
        }

        state.readBodies.add(value.docid);
        const queries = [...(state.queriesByDocId.get(value.docid) ?? [])];
        const extracted = extractPassagesV2(value.text, state.question, queries, { body: true });
        if (!extracted.truncated) {
          state.completeBodies.set(value.docid, rawText);
          return null;
        }
        return JSON.stringify({
          docid: value.docid,
          text: extracted.text,
          truncated: true,
          ...(extracted.omittedSections.length ? { omitted_sections: extracted.omittedSections } : {}),
          note: 'Read this ID again for the complete available text.',
        });
      }

      if (exec.name === 'search') {
        const query = exec.arguments?.query;
        if (typeof query !== 'string' || !Array.isArray(value)
          || !value.every(h => typeof h?.docid === 'string' && typeof h.snippet === 'string')) {
          return null;
        }

        const recordQuery = docid => {
          let set = state.queriesByDocId.get(docid);
          if (!set) {
            set = new Set();
            state.queriesByDocId.set(docid, set);
          }
          set.add(query);
        };

        // Preserve opening search batch byte-for-byte (protects titles, dates, attribution).
        if (state.decision <= 1) {
          for (const { docid, snippet } of value) {
            recordQuery(docid);
            const prior = state.seenSnippets.get(docid) ?? new Set();
            prior.add(snippet);
            state.seenSnippets.set(docid, prior);
          }
          return null;
        }

        const projected = value.map(({ docid, snippet }, rank) => {
          recordQuery(docid);
          const prior = state.seenSnippets.get(docid) ?? new Set();
          // Preserve Rank-0 (top-1 BM25 hit) snippet verbatim during early/mid exploration
          // (decisions 2..10) so multi-hop bridge entities are never clipped; in long trajectories
          // (decision > 10) switch Rank-0 to expanded fact-preserving extraction to bound cost.
          const excerpt = rank === 0 && state.decision <= 10
            ? snippet
            : extractPassagesV2(snippet, state.question, query, {
              body: false,
              expanded: rank <= 1,
            }).text;
          const alreadyCovered = prior.has(excerpt) || [...prior].some(shown =>
            shown === snippet || excerpt.split(PASSAGE_GAP).every(part => shown.includes(part)));
          if (alreadyCovered) return { docid, same_excerpt: true };
          prior.add(excerpt);
          state.seenSnippets.set(docid, prior);
          return { docid, snippet: excerpt };
        });

        return JSON.stringify(projected);
      }

      return null;
    },
  };
}

const READ_TOOLS = new Set(['read_file', 'view_file', 'cat', 'read']);
const SEARCH_TOOLS = new Set(['grep', 'ripgrep', 'rg', 'search_files', 'grep_search', 'find_files']);
const SHELL_TOOLS = new Set(['bash', 'shell', 'run_command', 'exec', 'terminal']);

function normalizeErrorSignature(text) {
  return text
    .replace(/\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?\b/gu, '<ts>')
    .replace(/\b\d+(?:\.\d+)?\s*(?:ms|s)\b/gu, '<dur>')
    .replace(/0x[0-9a-f]+/giu, '<hex>')
    .replace(/\s+/gu, ' ')
    .trim()
    .slice(-600);
}

/**
 * General Coding Agent adapter for standalone open-source DSH usage:
 * - Line-range-aware file read deduplication (pagination is never flagged as duplicate).
 * - Grep/search file-set overlap tracking.
 * - Shell/test output head+tail compaction and normalized error-loop detection.
 */
export function createCodingAdapter({
  compress = true,
  maxShellChars = 3600,
  keepHeadChars = 1100,
  keepTailChars = 2100,
  errorRepeatThreshold = 3,
} = {}) {
  return {
    name: 'coding',
    match: toolName => READ_TOOLS.has(toolName) || SEARCH_TOOLS.has(toolName) || SHELL_TOOLS.has(toolName),

    createState() {
      return {
        readRanges: new Map(),     // `${path}:${start}:${end}` -> content hash
        errorStreaks: new Map(),   // signature -> count
        lastErrorLoop: null,       // { tool, command, count, preview }
      };
    },

    observe(exec, result) {
      const text = result.content.map(b => (b.type === 'text' ? b.text : '')).join('');
      const args = exec.arguments && typeof exec.arguments === 'object' ? exec.arguments : {};
      if (READ_TOOLS.has(exec.name)) {
        const path = String(args.path ?? args.file_path ?? args.Path ?? '');
        const start = args.start_line ?? args.StartLine ?? args.offset ?? 1;
        const end = args.end_line ?? args.EndLine ?? args.limit ?? 'eof';
        const scopeKey = `${path}:${start}:${end}`;
        return {
          tool: 'coding_read',
          rawTool: exec.name,
          arguments: { path, start, end },
          callId: exec.callId,
          documents: path ? [{ id: scopeKey, path, text }] : [],
          error: result.isError,
        };
      }
      if (SEARCH_TOOLS.has(exec.name)) {
        const files = [...new Set((text.match(/^[^\s:]+\.[a-z0-9]{1,8}(?=:|$)/gmu) ?? []).slice(0, 30))];
        return {
          tool: 'coding_search',
          rawTool: exec.name,
          arguments: { query: String(args.query ?? args.pattern ?? args.Query ?? '') },
          callId: exec.callId,
          documents: files.map(f => ({ id: f, text })),
          error: result.isError,
        };
      }
      const command = String(args.command ?? args.cmd ?? args.CommandLine ?? '');
      const failed = result.isError || /\b(?:FAIL|FAILED|Error:|Traceback|AssertionError|exit code [1-9])\b/u.test(text);
      return {
        tool: 'coding_shell',
        rawTool: exec.name,
        arguments: { command },
        callId: exec.callId,
        documents: [{ id: command.split(/\s+/u)[0] || 'shell', text }],
        failed,
        error: result.isError,
      };
    },

    compress(exec, result, state) {
      const text = result.content.map(b => (b.type === 'text' ? b.text : '')).join('');
      const args = exec.arguments && typeof exec.arguments === 'object' ? exec.arguments : {};

      // Track identical error loops for shell/test commands.
      if (SHELL_TOOLS.has(exec.name)) {
        const command = String(args.command ?? args.cmd ?? args.CommandLine ?? '');
        const failed = result.isError || /\b(?:FAIL|FAILED|Error:|Traceback|AssertionError|exit code [1-9])\b/u.test(text);
        if (failed) {
          const cmdClass = command.trim().split(/\s+/u).slice(0, 2).join(' ');
          const normErr = normalizeErrorSignature(text);
          const sig = sha256(`${cmdClass}\n${normErr}`);
          const count = (state.errorStreaks.get(sig) ?? 0) + 1;
          state.errorStreaks.set(sig, count);
          if (count >= errorRepeatThreshold) {
            state.lastErrorLoop = { tool: exec.name, command: command.slice(0, 120), count, preview: normErr.slice(-220) };
          }
        } else {
          state.errorStreaks.clear();
          state.lastErrorLoop = null;
        }
        if (compress && text.length > maxShellChars) {
          const omitted = text.length - keepHeadChars - keepTailChars;
          return `${text.slice(0, keepHeadChars)}\n[… omitted ${omitted} chars of verbose output …]\n${text.slice(-keepTailChars)}`;
        }
        return null;
      }

      // Line-range-aware file read deduplication.
      if (compress && !result.isError && READ_TOOLS.has(exec.name)) {
        const path = String(args.path ?? args.file_path ?? args.Path ?? '');
        const start = args.start_line ?? args.StartLine ?? args.offset ?? 1;
        const end = args.end_line ?? args.EndLine ?? args.limit ?? 'eof';
        const scopeKey = `${path}:${start}:${end}`;
        const digest = sha256(text);
        if (path && state.readRanges.get(scopeKey) === digest) {
          return JSON.stringify({ path, range: [start, end], same_content: true });
        }
        if (path) state.readRanges.set(scopeKey, digest);
      }
      return null;
    },
  };
}
