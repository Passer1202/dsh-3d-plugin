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
  // In print, repository-relative links identify files in the Markdown
  // edition. Preserve working external source links only.
  return text
    .replace(/。<a href="(?!https:\/\/)[^"]*">[^<]+<\/a>(?: · <a href="(?!https:\/\/)[^"]*">[^<]+<\/a>)*(?=<\/p>)/g,'。')
    .replace(/<p><a href="(?!https:\/\/)[^"]*">[^<]+<\/a>(?: · <a href="(?!https:\/\/)[^"]*">[^<]+<\/a>)+<\/p>/g,
      '<p><em>逐题结果、原始精度数据和费用核对表均收录在仓库附录。</em></p>')
    .replace(/<a href="(?!https:\/\/)[^"]*">([^<]*)<\/a>/g,'$1')
    .replace(/<img src="([^"]+)" alt="([^"]*)">/g,(_,path,alt)=>{
      if (path !== 'artifacts/benchmark/iteration-v19/guidance.svg')
        assert.match(path,/^artifacts\/benchmark\/iteration-v18\/stages\/(screen1|confirmation)\/(comparison|costs|rounds|reading)\.svg$/);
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
  '<title>多轮检索问答中的检索引导与上下文压缩</title><style>'+style+'</style><body>'+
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
