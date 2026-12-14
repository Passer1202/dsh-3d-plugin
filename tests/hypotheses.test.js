import test from 'node:test';
import assert from 'node:assert/strict';
import { repeatedAssumptions } from '../src/hypotheses.js';
import { leanDetector } from '../src/lean-retrieval.js';
import { needsRecovery, withRecovery } from '../src/recovery.js';
import { readingQueue } from '../src/grounding.js';

const question='Which museum hosted an exhibition in 1997? The public balcony overlooks a canal.';
const read={type:'tool',tool:'get_document',result:{docid:'7',text:'The spring exhibition.'}};
const first={answer:'Confirmed. The spring exhibition was in the lake district [7]. I could not verify the balcony.',
  events:[read],steps:6,status:'completed',sessionLog:[]};

test('an inferred term must occur in multiple recent searches and be absent from the question',()=>{
  const repeated=['Museum EXHIBITION Amsterdam river river','central Amsterdam exhibition',
    'Museum Amsterdam 1997','Museum Delft 1997'];
  assert.deepEqual(repeatedAssumptions(question,repeated),['amsterdam']);
  assert.deepEqual(repeatedAssumptions(question,[...repeated,...Array(12).fill('canal exhibition')]),[]);
  assert.deepEqual(repeatedAssumptions(question,['Rome Rome Rome']),[]);
});

test('contrast gives an actionable early alternative and counts parallel queries only once per batch',async()=>{
  const d=leanDetector(question,'contrast');
  const notices=[];
  for(let step=1;step<=12;step++){
    for(let i=0;i<2;i++)d.record({tool:'search',arguments:{query:'Amsterdam exhibition '+step},
      documents:[{id:step+'-'+i,text:'Canal Museum'}]});
    d.record({tool:'search',arguments:{query:'Invisible word'},error:true,documents:[{id:'secret',text:'Hidden'}]});
    const r=await d.flush({});
    if(r.reminder) notices.push([step,r.reminder.message]);
  }
  assert.deepEqual(notices.map(n=>n[0]),[2,6]);
  assert.match(notices[0][1],/amsterdam/u);
  assert.match(notices[0][1],/competing interpretation/u);
  assert.match(notices[1][1],/independent fact/u);
  assert.doesNotMatch(JSON.stringify(notices),/Invisible|invisible|Hidden|secret/u);
});

test('a cited specific answer survives a late caveat, but an honest refusal still triggers',()=>{
  const trigger=(answer,events=first.events)=>needsRecovery('hypotheses',{...first,answer,events},100);
  assert.equal(trigger(first.answer),false);
  assert.equal(trigger('Confirmed. The date in [17] is unclear. I could not verify the exhibition.'),true);
  assert.equal(trigger('I was not able to identify the museum. Document [7] is unrelated.'),true);
  assert.equal(trigger("The corpus doesn't contain the requested name. It was not in [7]."),true);
  assert.equal(trigger('I cannot verify the exhibition [7].'),true);
  assert.equal(trigger('Lake Museum [7].'),false);
  assert.equal(needsRecovery('hypotheses',{...first,answer:'I cannot verify the date.',steps:99},100),false);
});

test('opening coverage keeps a low-ranked early hypothesis and spreads later slots across the timeline',()=>{
  const batches=Array.from({length:52},(_,i)=>({query:'museum '+i,
    hits:Array.from({length:5},(_,j)=>({docid:i+'-'+j,snippet:'Exhibition in a museum'}))}));
  const ids=readingQueue(question,batches,new Set(['0-3']),32,true).map(r=>r.hit.docid);
  assert.equal(ids.length,32);
  assert.equal(new Set(ids).size,32);
  assert.ok(ids.includes('1-4') && ids.includes('0-4') && !ids.includes('0-3'));
  assert.ok(ids.some(id=>parseInt(id)>45));
});

test('a fresh hypothesis check operates independently in the shared step budget',async()=>{
  const prefix={...first,answer:"I wasn't able to determine the answer."};
  const events=[];
  const out=await withRecovery({detectorOptions:{flashProfile:'hypotheses'},question,maxSteps:100,
    onEvent:e=>events.push(e),retrieval:{}},async opts=>{
      if(!opts.recoveryNotice){
        assert.equal(opts.detectorOptions.flashProfile,'contrast');
        return prefix;
      }
      assert.equal(opts.maxSteps,10);
      assert.match(opts.recoveryNotice,/different specific names/u);
      assert.doesNotMatch(opts.recoveryNotice,/wasn't able/u);
      return {...first,steps:4,events:[]};
    });
  assert.equal(out.steps,10);
  assert.equal(out.answer,first.answer);
  assert.equal(events.length,2);
});
