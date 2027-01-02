import { createRequire } from 'node:module';
import { readFileSync, readdirSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R='/tmp/claude-0/s/916673350983/scratchpad/tooling-eval/node_modules/ooxml-core/';
const pkg=JSON.parse(readFileSync(R+'package.json'));
const imp=(s)=>{const e=pkg.exports[s]; const p=typeof e==='string'?e:(e.import?.default??e.import??e.default); return import(pathToFileURL(R+p).href)};

const t=async(n,f,k=5)=>{const a=[];let r;for(let i=0;i<k;i++){const s=performance.now();r=await f();a.push(performance.now()-s)}a.sort((x,y)=>x-y);console.log(n.padEnd(46),'median',a[k>>1].toFixed(0),'ms  worst',a[k-1].toFixed(0));return r};
const docx={...await imp('./docx'),...await imp('./docx/load')},auto=await imp('./automation'),x={...await imp('./xlsx'),...await imp('./xlsx/load'),...await imp('./xlsx/collab')},p=await imp('./pptx');
const D='/tmp/claude-0/s/916673350983/scratchpad/tooling-eval/files/';
const base=new Uint8Array(readFileSync('/tmp/claude-0/s/916673350983/scratchpad/editor/long-60.docx'));
const a=await docx.loadDocument(base),b=await docx.loadDocument(base);const q=a.model.blocks.find(v=>v.runs?.[0]?.text?.length>80);q.runs[0].text+=' CHANGED';
await t('60 pages: clone the model and save it with another load',()=>b.save(structuredClone(a.model)));
const back=await docx.loadDocument(await b.save(structuredClone(a.model)));console.log('kept',back.model.blocks.some(v=>v.runs?.[0]?.text?.endsWith(' CHANGED')));
for(const f of ['road-finance.xlsx']){const w=new Uint8Array(readFileSync(D+f));await t(f+' load',()=>x.loadWorkbook(w,{fileName:f}));const e=async(s,at)=>{const k=await x.loadWorkbook(w,{fileName:f});auto.applyXlsxEdits(k,[{op:'setCells',sheet:0,cells:[{address:at,input:s}]}]);return x.saveWorkbook(k,'xlsx')};const m=await e('11','Z1'),h=await e('22','Z9');const r=await t(f+' engine merge',()=>x.mergeWorkbookSnapshots(w,m,h));console.log(r.status)}
for(const f of ['co2-talk.pptx','talk.pptx']){const w=readFileSync(D+f).buffer.slice(0);const u=new Uint8Array(readFileSync(D+f));await t(f+' load',()=>new p.PptxHandler().load(u.slice().buffer));const e=async(i)=>{const h=new p.PptxHandler();const d=await h.load(u.slice().buffer);d.slides[i].elements[0].x+=10;return new Uint8Array(await h.save(d.slides))};const m=await e(0),h=await e(1);const fn=p.mergePptxSnapshots??(await imp('./pptx/editor')).mergePptxSnapshots;const r=await t(f+' engine merge',()=>fn(u,m,h));console.log(r.status)}
