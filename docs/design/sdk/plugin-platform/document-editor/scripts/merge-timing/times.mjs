import { createRequire } from 'node:module';
import { readFileSync, readdirSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R='/tmp/claude-0/s/916673350983/scratchpad/tooling-eval/node_modules/ooxml-core/';
const pkg=JSON.parse(readFileSync(R+'package.json'));
const imp=(s)=>{const e=pkg.exports[s]; const p=typeof e==='string'?e:(e.import?.default??e.import??e.default); return import(pathToFileURL(R+p).href)};
const docx={...await imp('./docx'),...await imp('./docx/load')}; const auto=await imp('./automation');
const t=async(n,f,k=5)=>{const a=[];let r;for(let i=0;i<k;i++){const s=performance.now();r=await f();a.push(performance.now()-s)}a.sort((x,y)=>x-y);console.log(n.padEnd(46),'median',a[k>>1].toFixed(0),'ms  worst',a[k-1].toFixed(0));return r};
for(const f of [R+'../../files/report.docx','/tmp/claude-0/s/916673350983/scratchpad/editor/long-60.docx']){
 const base=new Uint8Array(readFileSync(f)); console.log('\n',f.split('/').pop(),base.length);
 const l=await t('load',()=>docx.loadDocument(base));
 const ps=l.model.blocks.filter(b=>b.type==='paragraph'&&b.runs?.length===1&&b.runs[0].text?.length>80);
 console.log('blocks',l.model.blocks.length,'paras',ps.length);
 const ed=(p,x)=>auto.applyDocxEdits(base,[{op:'setRunText',paragraphId:p.id,runIndex:0,text:p.runs[0].text+x}]).then(r=>r.bytes);
 const mine=await t('one edit: load, edit, save',()=>ed(ps[2],' MINE')); const theirs=await ed(ps.at(-3),' THEIRS');
 const m=await t('mergeDocxSnapshots, far apart',()=>docx.mergeDocxSnapshots(base,mine,theirs)); console.log(m.status);
 await t('save a loaded model',()=>l.save(l.model));
 const th=await docx.loadDocument(theirs);
 await t('hash every block (JSON)',()=>{const h=b=>JSON.stringify({...b,id:undefined});const a=l.model.blocks.map(h),c=th.model.blocks.map(h);return a.filter((x,i)=>x!==c[i]).length});
 const d=l.model.blocks.map(b=>JSON.stringify({...b,id:undefined}));console.log('changed',th.model.blocks.filter((b,i)=>JSON.stringify({...b,id:undefined})!==d[i]).length);
 await t('structuredClone(model)',()=>{try{return structuredClone(th.model)}catch(e){console.log(String(e).slice(0,100))}});
}
