import { createRequire } from 'node:module';
import { readFileSync, readdirSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
const R='/tmp/claude-0/s/916673350983/scratchpad/tooling-eval/node_modules/ooxml-core/';
const pkg=JSON.parse(readFileSync(R+'package.json'));
const imp=(s)=>{const e=pkg.exports[s]; const p=typeof e==='string'?e:(e.import?.default??e.import??e.default); return import(pathToFileURL(R+p).href)};
const docx={...await imp('./docx'),...await imp('./docx/load')}; const auto=await imp('./automation');
const t=async(n,f,k=5)=>{const a=[];let r;for(let i=0;i<k;i++){const s=performance.now();r=await f();a.push(performance.now()-s)}a.sort((x,y)=>x-y);console.log(n.padEnd(46),'median',a[k>>1].toFixed(0),'ms  worst',a[k-1].toFixed(0));return r};
const f='/tmp/claude-0/s/916673350983/scratchpad/editor/long-60.docx';const base=new Uint8Array(readFileSync(f));
const L=await docx.loadDocument(base);const ps=L.model.blocks.filter(b=>b.type==='paragraph'&&b.runs?.length===1&&b.runs[0].text?.length>80);
const E=(list)=>auto.applyDocxEdits(base,list).then(r=>r.bytes);
const set=(p,x)=>({op:'setRunText',paragraphId:p.id,runIndex:0,text:p.runs[0].text+x});
const mine=await E([set(ps[2],' MINE'),{op:'insertParagraphs',paragraphId:ps[5].id,paragraphs:[{text:'MINE NEW'}]}]);
const theirs=await E([set(ps.at(-3),' THEIRS'),{op:'insertParagraphs',paragraphId:ps[1].id,paragraphs:[{text:'THEIRS NEW'}]},{op:'deleteParagraph',paragraphId:ps[9].id}]);
// what differs between two loads of base, and for one edit
const [b,m,t2]=await Promise.all([base,mine,theirs].map(x=>docx.loadDocument(x)));
const drop=(k,v)=>k==='id'||k==='sourceIndex'?undefined:v; const h=x=>JSON.stringify(x,drop);
{const t0=await docx.loadDocument(await E([set(ps.at(-3),' X')]));let n=0;b.model.blocks.forEach((x,i)=>{const a=h(x),c=h(t0.model.blocks[i]);if(a!==c&&n++<3){let j=0;while(a[j]===c[j])j++;console.log(x.type,a.slice(Math.max(0,j-60),j+60),'|||',c.slice(Math.max(0,j-10),j+60))}});console.log('differs',n)}
function diff(A,B){ // patience by unique hash, then LCS on gaps (small)
 const a=A.map(h),c=B.map(h);const pairs=[];let s=0;while(s<a.length&&s<c.length&&a[s]===c[s])pairs.push([s,s++]);let ea=a.length,ec=c.length;const tail=[];while(ea>s&&ec>s&&a[ea-1]===c[ec-1])tail.unshift([--ea,--ec]);
 const cnt=(l,f,t)=>{const m=new Map;for(let i=f;i<t;i++)m.set(l[i],(m.get(l[i])??0)+1);return m};const ca=cnt(a,s,ea),cc=cnt(c,s,ec);const at=new Map;for(let i=s;i<ec;i++)if(cc.get(c[i])===1)at.set(c[i],i);
 let cand=[];for(let i=s;i<ea;i++)if(ca.get(a[i])===1&&at.has(a[i]))cand.push([i,at.get(a[i])]);
 // longest increasing
 const best=[],prev=[];let end=-1;const tails=[];cand.forEach(([,y],i)=>{let lo=0,hi=tails.length;while(lo<hi){const k=lo+hi>>1;cand[tails[k]][1]<y?lo=k+1:hi=k}prev[i]=lo?tails[lo-1]:-1;tails[lo]=i});
 const inc=[];for(let i=tails.at(-1)??-1;i>=0;i=prev[i])inc.unshift(cand[i]);
 const anchors=[...inc,[ea,ec]];let x=s,y=s;for(const [p,q] of anchors){while(x<p&&y<q&&a[x]===c[y])pairs.push([x++,y++]);let u=p,v=q;const back=[];while(u>x&&v>y&&a[u-1]===c[v-1])back.unshift([--u,--v]);pairs.push(...back);if(p<ea)pairs.push([p,q]);x=p+1;y=q+1}
 return [...pairs,...tail]}
const gaps=(pairs,n,k)=>{const g=[];let x=0,y=0;for(const [p,q] of [...pairs,[n,k]]){if(p>x||q>y)g.push([x,p,y,q]);x=p+1;y=q+1}return g};
await t('compare base with both',()=>[gaps(diff(b.model.blocks,m.model.blocks),b.model.blocks.length,m.model.blocks.length),gaps(diff(b.model.blocks,t2.model.blocks),b.model.blocks.length,t2.model.blocks.length)]);
const gm=gaps(diff(b.model.blocks,m.model.blocks),b.model.blocks.length,m.model.blocks.length),gt=gaps(diff(b.model.blocks,t2.model.blocks),b.model.blocks.length,t2.model.blocks.length);console.log('mine',gm,'theirs',gt);
// put mine's blocks into theirs, whose package is the one saved
const merged=await t('block merge with load of three and save',async()=>{const [bb,mm,tt]=await Promise.all([base,mine,theirs].map(x=>docx.loadDocument(x)));const A=gaps(diff(bb.model.blocks,mm.model.blocks),bb.model.blocks.length,mm.model.blocks.length),T=gaps(diff(bb.model.blocks,tt.model.blocks),bb.model.blocks.length,tt.model.blocks.length);
 const at=i=>{let d=0;for(const [a,z,y,q] of T){if(z<=i&&!(a===i&&z===i))d+=(q-y)-(z-a)}return i+d};const out=[...tt.model.blocks];let k=0;
 for(const [a,z,y,q] of A.reverse()){const ins=structuredClone(mm.model.blocks.slice(y,q)).map(v=>({...v,id:'m'+(++k)+v.id}));out.splice(at(a),z-a,...ins)}
 tt.model.blocks=out;return tt.save(tt.model)});
const r=(await docx.loadDocument(merged)).model.blocks.map(x=>x.runs?.map(r=>r.text).join('')??'');
console.log('blocks',r.length,['MINE','MINE NEW','THEIRS','THEIRS NEW'].map(w=>[w,r.filter(x=>x.endsWith(w)).length]));
const e=await docx.mergeDocxSnapshots(base,mine,theirs);console.log('engine',e.status);if(e.bytes){const q=(await docx.loadDocument(e.bytes)).model.blocks.map(x=>x.runs?.map(r=>r.text).join('')??'');console.log('same text as the engine merge',JSON.stringify(q)===JSON.stringify(r))}
