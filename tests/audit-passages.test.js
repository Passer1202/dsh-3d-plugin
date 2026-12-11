import assert from 'node:assert/strict';
import test from 'node:test';
import { auditPassages } from '../src/audit-passages.js';

const returned = (id, text) => ({ type: 'tool', tool: 'get_document', documents: [{ id, text }] });

test('an audit recovers an earlier passage without spending another document or character', () => {
  const evidence = 'The original ferry contract was signed by the port authority in June.';
  const events = [returned('early', 'General background. '.repeat(100) + evidence + ' More background.'.repeat(70))];
  for (let number = 0; number < 7; number++) {
    events.push(returned(String(number), 'More general records of travel. '.repeat(140)));
  }
  const draft = 'I cannot identify the signatory from [6].';
  const baseline = auditPassages(events, draft);
  const selected = auditPassages(events, draft, 'Who signed the original ferry contract?');
  assert.equal(baseline.length, 7);
  assert.equal(selected.length, 7);
  assert(baseline.every(passage => passage.id !== 'early'));
  assert(selected.find(passage => passage.id === 'early').text.includes(evidence));
  assert.deepEqual(selected[0], baseline[0]);
  assert.equal(selected.filter((passage, index) => passage.text === baseline[index].text).length, 6);
  assert(selected.every((passage, index) => passage.text.length <= baseline[index].text.length));
});

test('an audit preserves all seven cited passages and ignores failed retrievals', () => {
  const events = [returned('older', 'The bridge was completed in June.')];
  for (let number = 0; number < 7; number++) events.push(returned(String(number), 'Background.'));
  events.push({ ...returned('error', 'The bridge completion date is June.'), error: true });
  const draft = 'The sources are [0], [1], [2], [3], [4], [5] and [6].';
  assert.deepEqual(auditPassages(events, draft, 'What is the bridge completion date?'), auditPassages(events, draft));
});
