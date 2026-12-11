const director = { id: 'bio-7', text: 'Lea Park directed the documentary Silver Harbor.' };
const profile = { id: 'profile-4', text: 'Lea Park is a documentary filmmaker.' };
const debut = { id: 'bio-7', text: `${director.text} Her first feature, Glass Island, debuted in 2014.` };
const question = 'In which year did the director of Silver Harbor release her first feature?';
export const fixturePivotQuery = 'Lea Park filmography and feature debut year';

const search = (query, documents) => ({ tool: 'search', arguments: { query }, documents });
const read = (id, text) => ({ tool: 'get_document', arguments: { doc_id: id }, documents: [{ id, text }] });
const sameSearch = search('Silver Harbor director', [director, profile]);
const readBio = read(director.id, director.text);
const readProfile = read(profile.id, profile.text);

export const cases = [
  {
    id: 'exact-repeat', question, batches: Array.from({ length: 8 }, () => [sameSearch]),
    expectedUpstream: [3, 5, 8], expectedProgress: 'stalled',
  },
  {
    id: 'paraphrased-search', question, batches: [
      [sameSearch],
      [search('filmmaker of Silver Harbor', [profile, director])],
      [search('who made Silver Harbor documentary', [director, profile])],
    ],
    expectedUpstream: [], expectedProgress: 'stalled',
  },
  {
    id: 'alternating-reads', question, batches: [[readBio], [readProfile], [readBio], [readProfile], [readBio], [readProfile]],
    expectedUpstream: [], expectedProgress: 'stalled',
  },
  {
    id: 'summary-to-full-text', question, batches: [
      [sameSearch],
      [search('filmmaker of Silver Harbor', [director, profile])],
      [search('who made Silver Harbor documentary', [profile, director]), read(debut.id, debut.text)],
    ],
    expectedUpstream: [], expectedProgress: 'progress',
  },
  {
    id: 'same-query-new-contents', question, batches: [
      [sameSearch],
      [search(sameSearch.arguments.query, [director, { ...profile, text: 'Early film: Glass Island.' }])],
      [search(sameSearch.arguments.query, [debut, profile])],
    ],
    expectedUpstream: [3], expectedProgress: 'progress',
  },
  {
    id: 'different-evidence', question, batches: [
      [sameSearch],
      [search('Lea Park first feature', [{ id: 'career-8', text: 'Her first feature was Glass Island.' }])],
      [search('Glass Island opening', [{ id: 'release-5', text: 'Glass Island opened in 2014.' }])],
    ],
    expectedUpstream: [], expectedProgress: 'progress',
  },
];

export function fixtureVerdict(status, { candidate, history, batch }) {
  const calls = status === 'progress' ? batch : [...history, ...batch].filter(({ id }) => candidate.callIds.includes(id));
  const evidence = calls
    .flatMap(({ id, documents }) => documents.map((document) => ({
      callId: id,
      documentId: document.id,
      quote: document.text.slice(0, 80),
    })));
  return {
    status,
    evidence,
    gap: 'The release year of the first feature is still unverified.',
    nextAction: { tool: 'search', query: fixturePivotQuery,
      lead: { quote: 'Lea Park', callId: evidence[0]?.callId, documentId: evidence[0]?.documentId } },
  };
}
