// three-way merge: base = file; mine = the person's edit; theirs = the agent's edit
import * as A from 'ooxml-core/automation'; import { pptxTools } from 'ooxml-core/pptx/automation';
import * as D from 'ooxml-core/docx'; import * as X from 'ooxml-core/xlsx/collab'; import * as P from 'ooxml-core/pptx'; import { loadXlsx } from 'ooxml-core/xlsx';
import { read, FILES } from './files.mjs';
const T=n=>[...A.docxTools,...A.xlsxTools,...pptxTools].find(t=>t.name===n);
console.log('exports', 'mergeDocxSnapshots' in D,'mergeWorkbookSnapshots' in X,'mergePptxSnapshots' in P);
const say=(n,r,t)=>console.log(n,r.status,Math.round(t)+'ms','issues',r.issues,'overlaps',(r.overlaps||[]).map(o=>[o.kind,o.where,o.mine?.text?.slice(0,60),o.theirs?.text?.slice(0,60)]));
{const b=read(FILES.docx[0]);const ps=A.docxBodyParagraphs? (await T('docx_inspect').run(b,{})).paragraphs??(await T('docx_inspect').run(b,{})).blocks:[];
 const big=ps.filter(p=>p.type==='paragraph'&&p.runs?.length&&(p.runs[0].text||'').length>60);
 const ed=(p,f)=>A.applyDocxEdits(b,[{op:'setRunText',paragraphId:p.id,runIndex:0,text:f(p.runs[0].text)}]).then(r=>r.bytes);
 const m1=await ed(big[0],t=>'PERSON '+t), t1=await ed(big[1],t=>'AGENT '+t);
 let t=performance.now();let r=await D.mergeDocxSnapshots(b,m1,t1);say('docx different paragraphs',r,performance.now()-t);if(r.bytes){const q=JSON.stringify(await T('docx_inspect').run(r.bytes,{}));console.log('  both kept',q.includes('PERSON '),q.includes('AGENT '));}
 const t2=await ed(big[0],x=>x+' AGENT');t=performance.now();r=await D.mergeDocxSnapshots(b,m1,t2);say('docx same paragraph, start and end',r,performance.now()-t);if(r.bytes){const q=JSON.stringify(await T('docx_inspect').run(r.bytes,{}));console.log('  both kept',q.includes('PERSON '),q.includes(' AGENT'));}
 const t3=await ed(big[0],x=>'AGENT '+x.slice(10));t=performance.now();r=await D.mergeDocxSnapshots(b,m1,t3);say('docx same words',r,performance.now()-t);
 if(r.overlaps?.length){const c=await D.mergeDocxSnapshots(b,m1,t3,{choices:Object.fromEntries(r.overlaps.map(o=>[o.id,'mine']))});say('docx same words, choices mine',c,0);}
 const t4=(await A.applyDocxEdits(b,[{op:'insertParagraphs',paragraphId:big[1].id,paragraphs:[{text:'AGENT new paragraph'}]}]).catch(e=>({err:e.message})));if(t4.err)console.log(t4.err);else{r=await D.mergeDocxSnapshots(b,m1,t4.bytes);say('docx person types, agent inserts paragraph',r,0);}
}
{const b=read('vehicle-miles.xlsx');const set=(a,i,s=0)=>T('xlsx_set_cells').run(b,{sheetIndex:s,cells:[{address:a,input:i}]}).then(r=>r.bytes);
 const m=await set('B8','111'),t1=await set('C9','222'),t2=await set('B8','333');
 let t=performance.now();let r=await X.mergeWorkbookSnapshots(b,m,t1);say('xlsx different cells',r,performance.now()-t);
 if(r.bytes){const v=await A.readXlsxRange(r.bytes,0,'B8:C9');console.log('  ',JSON.stringify(v).slice(0,400));}
 r=await X.mergeWorkbookSnapshots(b,m,t2);say('xlsx same cell',r,0);}
{const b=read(FILES.pptx[0]);const h=new P.PptxHandler();const d=await h.load(b.slice().buffer);
 const g=await T('get_slide').run(b,{slideIndex:1});const els=d.slides[1].elements.filter(e=>e.text);console.log(els.map(e=>[e.id,e.type,e.text.slice(0,30)]));
 const e1=els[0],e2=els[1];
 const up=(e,x)=>T('update_element').run(b,{slideIndex:1,elementId:e.id,...x}).then(r=>r.bytes??Promise.reject(new Error(JSON.stringify(r).slice(0,300))));
 try{const m=await up(e1,{text:'PERSON TITLE'}),t1=await up(e2,{text:'AGENT TEXT'}),t2=await up(e1,{text:'AGENT TITLE'});
 let t=performance.now();let r=await P.mergePptxSnapshots(b,m,t1);say('pptx different shapes',r,performance.now()-t);
 if(r.bytes){const h2=new P.PptxHandler();const q=JSON.stringify((await h2.load(r.bytes.slice().buffer)).slides[1].elements.map(e=>e.text));console.log('  both',q.includes('PERSON TITLE'),q.includes('AGENT TEXT'));}
 r=await P.mergePptxSnapshots(b,m,t2);say('pptx same title',r,0);}catch(e){console.log(e.message);}
}
