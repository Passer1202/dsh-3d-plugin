// Print the public Markdown and embedded vector charts. Run outside the
// benchmark environment, with marked, Playwright and Chrome available locally.
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { mkdirSync, readFileSync, writeFileSync } = require('node:fs');
const { resolve, dirname } = require('node:path');
const { marked } = require('marked');
const { chromium } = require('playwright');
const root = resolve(__dirname,'../..');
const draft = process.argv.includes('--preview');
const work = resolve(root,'tmp/pdfs');
const output = draft ? resolve(work,'preview.pdf') : resolve(root,'output/pdf/检索引导插件实验报告.pdf');
const source = readFileSync(draft ? resolve(work,'preview.md') : resolve(root,'实验报告.md'),'utf8');
const style = readFileSync(resolve(__dirname,'paper.css'),'utf8');
const pages = source.trim().split(/\n*<!-- page -->\n*/);
const two = n => String(n).padStart(2,'0');

function render(md) {
  const text=marked.parse(md,{gfm:true});
  // A reader of the PDF should be able to open the same evidence as a
  // reader on GitHub. Ship no local paths or links to the private run files.
  const url='https://github.com/Passer1202/dsh-3d-plugin/blob/antigravity/guided-v2-experiment/';
  return text
    .replace(/<a href="(?!https:\/\/)([^"]+)">/g,(_,path)=>{
      assert.match(path,/^(artifacts\/benchmark\/|src\/|research\/|evaluation\/|docs\/)/);
      assert.ok(!path.includes('..') && !path.includes('/runs/'));
      return '<a href="'+url+path+'">';
    })
    .replace(/<img src="([^"]+)" alt="([^"]*)">/g,(_,path,alt)=>{
      const prefix='artifacts/benchmark/';
      assert.ok([
        /^iteration-v18\/stages\/(screen1|confirmation)\/(comparison|costs|rounds|reading)\.svg$/,
        /^iteration-v(19|21)\/guidance\.svg$/,
        /^iteration-v20\/paper\/(comparison|costs|rounds)\.svg$/,
      ].some(pattern=>path.startsWith(prefix) && pattern.test(path.slice(prefix.length))),'Unknown paper figure');
      const data=readFileSync(resolve(root,path)).toString('base64');
      return '<img src="data:image/svg+xml;base64,'+data+'" alt="'+alt+'">';
    });
}

const sections=pages.map((md,i)=>{
  const head=draft?'排版校验稿':'智能软件工程　/　课程研究报告';
  return '<section><header><div><b></b> '+head+'</div><span>DEEPSEEK HARNESS　 /　 FLASH 1214</span></header>'+
    '<main><article>'+render(md)+'</article></main>'+
    '<footer><span>检索引导与多轮问答　 ·　 BrowseComp-Plus</span><strong>'+two(i+1)+
    '　 /　 '+two(pages.length)+'</strong></footer></section>';
});
const html='<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">'+
  '<title>DeepSeek Harness 官方插件与 guided-v2 的配对实验</title><style>'+style+'</style><body>'+
  sections.join('\n')+'</body></html>';

async function print() {
  mkdirSync(work,{recursive:true});
  mkdirSync(dirname(output),{recursive:true});
  writeFileSync(resolve(work,'print.html'),html);
  const browser=await chromium.launch({channel:'chrome',headless:true});
  try {
    const context=await browser.newContext({offline:true,javaScriptEnabled:false});
    const page=await context.newPage();
    await page.emulateMedia({media:'print'});
    await page.setContent(html,{waitUntil:'load'});
    const report=await page.evaluate(async()=>{
      await document.fonts.ready;
      await Promise.all([...document.images].map(image=>image.decode()));
      return [...document.querySelectorAll('main')].map((node,i)=>{
        const content=node.firstElementChild;
        const avail=node.getBoundingClientRect().height;
        const used=content.getBoundingClientRect().height;
        return {page:i+1,bottomSpace:Math.floor(avail-used),overflow:node.scrollWidth-node.clientWidth};
      });
    });
    console.log(JSON.stringify(report));
    if(!draft) {
      assert.ok(report.every(x=>x.bottomSpace>=0 && !x.overflow),'A page has overflowed');
      assert.ok(!source.includes('排版校验稿') && !source.includes('待更新'),'Draft content');
    }
    const raw = draft ? output : resolve(work, 'chrome-print.pdf');
    await page.pdf({path:raw,printBackground:true,preferCSSPageSize:true,tagged:true,outline:true});
    if (!draft) {
      execFileSync(process.env.PDF_PYTHON || 'python3',
        ['-B', resolve(__dirname, 'normalize_pdf_text.py'), raw, output], {stdio:'inherit'});
    }
  } finally {
    await browser.close();
  }
}
print().catch(e=>{console.error(e);process.exitCode=1;});
