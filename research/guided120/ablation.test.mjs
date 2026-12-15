// Synthetic agent sessions only. Do not use a real retriever or provider.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { preflight, task, reserveFor, settings } from './ablation.mjs';
import { omitGuidance } from '../flash1214/ablate.mjs';
const plan=settings();
test('independent synthetic sessions isolate ordinary progress reminders',async()=>{
  await preflight(plan);
});
test('masking preserves identical user data, tool content, guards and finalization',()=>{
  const tip='Open the lead';
  const other=[{role:'user',content:'verify'}, {role:'user',content:'last step'}];
  const data={model:'test',messages:[{role:'user',content:tip},{role:'tool',content:tip},
    {role:'user',content:tip},...other]};
  const wire=JSON.stringify(data);
  assert.deepEqual(JSON.parse(omitGuidance(wire,[tip])).messages,[...data.messages.slice(0,2),...other]);
  assert.equal(omitGuidance(wire,[]),wire);
  assert.throws(()=>omitGuidance(wire,['missing']));
  assert.ok(reserveFor(wire)>4*4096/1e6);
});
test('both arms still steer an early refusal and keep a final-turn instruction',async()=>{
  for(const arm of ['M','G']){
    const local=structuredClone(plan);
    local.config.agent.maxSteps=4;
    const wires=[],events=[];
    const {result}=await task({arm,plan:local,question:'Identify a historical exhibition.',
      retrieval:{search:async()=>[{docid:'sample',snippet:'Sample'}],getDocument:async()=>null},
      onEvent:e=>events.push(e),send:async(_,opts)=>{
        wires.push(JSON.parse(opts.body).messages);
        const i=wires.length;
        const message=i===1?{tool_calls:['x','y'].map(id=>({id,type:'function',
          function:{name:'search',arguments:JSON.stringify({query:id})}}))}:
          i===2?{content:'I am unable to identify this exhibition.'}:
          i===3?{tool_calls:[{id:'z',type:'function',function:{name:'search',arguments:'{"query":"z"}'}}]}:
          {content:'Sample [sample]'};
        return Response.json({model:'deepseek-flash',id:'x'+i,usage:{prompt_tokens:20,completion_tokens:3,
          prompt_cache_hit_tokens:0},choices:[{message,finish_reason:message.tool_calls?'tool_calls':'stop'}]});
      }});
    assert.equal(result.status,'completed');
    assert.equal(events.filter(e=>e.type==='refusal_guard').length,1);
    assert.ok(wires[2].some(m=>m.role==='user' && m.content.startsWith('Do not give up yet')));
    assert.ok(wires[3].some(m=>m.role==='user' && m.content.startsWith('This is your last')));
  }
});
