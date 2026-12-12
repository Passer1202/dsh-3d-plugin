"""Prepare the original 12 development prompts for a same-model Flash comparison."""
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
EVALUATION = HERE.parents[3] / 'evaluation'
sys.path.insert(0, str(EVALUATION))
from blind_judge import read_json, write_private, json_lines
from confirmation import load_protocol, flash_settings

source = HERE.parents[1] / 'iteration-v10'
archive = load_protocol(source / 'protocol.json', 'development')
plan = load_protocol(HERE.parent / 'protocol.json', 'development')
ids = archive['cohorts']['development'][:12]
if ids != archive['developmentSelection']['reusedQuestionIds'] or len(ids) != 12:
    raise ValueError('Expected the original v10 questions in frozen order')
text = (source / 'development-questions.jsonl').read_bytes()
if sha256(text).hexdigest() != plan['developmentSelection']['sourceV10QuestionsSha256']:
    raise ValueError('Unexpected question source')
questions = [json.loads(line) for line in text.splitlines()][:12]
if [r['query_id'] for r in questions] != ids or any(set(r) != {'query_id','query'} for r in questions):
    raise ValueError('Unexpected question-only payload')
payload = json_lines(questions)
keys = ['version', 'groups', 'maxSteps', 'timeoutMs', 'datasetRevision', 'indexRevision', 'sourceGitBlob',
        'criteria', 'infrastructure', 'grading', 'developmentOnly', 'excludedQuestionIds']
protocol = {k: plan[k] for k in keys}
protocol.update(model='deepseek-flash', flashSettings=flash_settings(read_json(EVALUATION / 'config.json')),
                cohorts={'development': ids}, selection='First 12 development questions from the frozen v10 order.',
                questionSha256=sha256(payload.encode()).hexdigest(),
                decision='Descriptive transfer test only. Compare official A and current C on all 12. No candidate selection.',
                budget='Stop sending at 7.5 estimated CNY, excluding requests already in flight. No reference access before completion.')
for filename, contents in [('questions.jsonl', payload), ('protocol.json', json.dumps(protocol, indent=2) + '\n')]:
    target = HERE / filename
    if not target.exists():
        write_private(target, contents)
    elif target.read_text() != contents:
        raise ValueError(f'Existing {filename} differs')
load_protocol(HERE / 'protocol.json', 'development')
print('Verified 12 Flash development questions.')
