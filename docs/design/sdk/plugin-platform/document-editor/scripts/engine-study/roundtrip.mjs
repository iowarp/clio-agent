import { writeFileSync } from 'node:fs'; import { basename } from 'node:path';
import JSZip from 'jszip';
import * as A from 'ooxml-core/automation'; import { pptxTools } from 'ooxml-core/pptx/automation';
import { loadDocx } from 'ooxml-core/docx'; import { loadXlsx } from 'ooxml-core/xlsx'; import { saveWorkbook } from 'ooxml-core/xlsx/load'; import { PptxHandler } from 'ooxml-core/pptx';
import { FILES, read } from './files.mjs';
const parts=async b=>{const z=await JSZip.loadAsync(b);const o={};for(const n of Object.keys(z.files))if(!z.files[n].dir)o[n]=await z.files[n].async('nodebuffer');return o;};
async function diff(a,b){const x=await parts(a),y=await parts(b);const r={same:0,changed:[],dropped:[],added:[]};
 for(const n in x){if(!(n in y))r.dropped.push(n);else if(x[n].equals(y[n]))r.same++;else r.changed.push(`${n} ${x[n].length}->${y[n].length}`);}
 for(const n in y)if(!(n in x))r.added.push(n);return r;}
const tool=n=>[...A.docxTools,...A.xlsxTools,...pptxTools].find(t=>t.name===n);
const show=(f,l,t,d)=>console.log(JSON.stringify({file:basename(f),step:l,ms:Math.round(t),...d}));
for(const f of FILES.docx){const b=read(f);let t=performance.now();
 try{const l=await loadDocx(b);const s=await l.save();show(f,'no-op save',performance.now()-t,{identical:Buffer.from(s).equals(Buffer.from(b)),...(await diff(b,s))});
 const m=l.model.blocks.filter(x=>x.type==='paragraph'||x.kind==='paragraph'); 
 const ins=await tool('docx_inspect').run(b,{}); const ps=(ins.paragraphs||ins.blocks||[]);
 if(f===FILES.docx[0])console.log(JSON.stringify(ps.slice(0,2)).slice(0,900));
 const flat=[];const walk=o=>{if(o&&typeof o==='object'){if(Array.isArray(o))o.forEach(walk);else{if(o.runs&&(o.id||o.paragraphId))flat.push(o);Object.values(o).forEach(walk);}}};walk(ins);
 let done=false;for(const p of flat){for(let i=0;i<p.runs.length;i++){const r=p.runs[i];const tx=r.text??'';const w=/[A-Za-z]{5,}/.exec(tx);if(!w||done)continue;
  try{t=performance.now();const e=await A.applyDocxEdits(b,[{op:'setRunText',paragraphId:p.id??p.paragraphId,runIndex:r.index??i,text:tx.replace(w[0],'EDITEDWORD')}]);
  done=true;writeFileSync('out/'+basename(f,'.docx')+'.edited.docx',e.bytes);const again=await A.findDocxText(e.bytes,'EDITEDWORD').catch(x=>x.message);
  show(f,'one word '+w[0],performance.now()-t,{...(await diff(b,e.bytes)),found:JSON.stringify(again).includes('EDITEDWORD'),warnings:e.warnings});}catch(x){if(!done)console.log('  refused run:',x.message.slice(0,160));}}if(done)break;}
 }catch(x){console.log(f,'ERR',x.stack.slice(0,500));}}
for(const f of FILES.pptx){const b=read(f);let t=performance.now();try{
 const h=new PptxHandler();const d=await h.load(b.slice().buffer);const s=await h.save(d.slides);show(f,'no-op save',performance.now()-t,{identical:Buffer.from(s).equals(Buffer.from(b)),...(await diff(b,s)),warnings:(d.warnings||[]).map(w=>w.code)});
 const txt=JSON.stringify(d.slides.map(s=>s.elements.map(e=>e.text)));const w=/[A-Za-z]{6,}/.exec(txt)[0];t=performance.now();
 const e=await tool('replace_text').run(b,{query:w,replacement:'EDITEDWORD'}).catch(x=>({err:x.message}));if(e.err||!e.bytes){console.log(JSON.stringify(e).slice(0,400));continue;}
 writeFileSync('out/'+basename(f,'.pptx')+'.edited.pptx',e.bytes);show(f,'one word '+w,performance.now()-t,{...(await diff(b,e.bytes)),report:JSON.stringify(e.result??{}).slice(0,150)});
 }catch(x){console.log(f,'ERR',x.stack.slice(0,500));}}
for(const f of FILES.xlsx){const b=read(f);let t=performance.now();try{
 const wb=await loadXlsx(b);const s=await saveWorkbook(wb,'xlsx');show(f,'no-op save',performance.now()-t,{identical:Buffer.from(s).equals(Buffer.from(b)),...(await diff(b,s)),warnings:wb.warnings});
 let cell;wb.sheets.some((sh,i)=>{for(const [r,row] of sh.rows)for(const [c,ce] of row){const v=typeof ce.value==='string'?ce.value:ce.value?.text; if(typeof v==='string'&&/[A-Za-z]{4}/.test(v)&&!ce.formula){cell={i,a:String.fromCharCode(65+c)+(r+1),v:ce.value};return c<26;}}});
 t=performance.now();const e=await tool('xlsx_set_cells').run(b,{sheetIndex:cell.i,cells:[{address:cell.a,input:'EDITEDWORD'}]}).catch(x=>({err:x.message}));
 if(!e.bytes){console.log(f,JSON.stringify(e).slice(0,500));continue;}
 writeFileSync('out/'+f.replace(/\.xls/,'.edited.xls'),e.bytes);const a=await loadXlsx(e.bytes);show(f,'one cell '+cell.a,performance.now()-t,{...(await diff(b,e.bytes)),report:JSON.stringify(e.result??{}).slice(0,150),sheets:[wb.sheets.length,a.sheets.length]});
 }catch(x){console.log(f,'ERR',x.stack.slice(0,500));}}
