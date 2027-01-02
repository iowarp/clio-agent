// surface only, Word: agent's bytes -> merge -> loadDocx -> applyDocumentModel. Plus same-file check and a new picture.
import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path,read} from './files.mjs'; import * as A from 'ooxml-core/automation'; import JSZip from 'jszip'; import {writeFileSync} from 'node:fs';
const s=await serve();const {b,p}=await open(`${s.url}/docx/index.html`);
await p.evaluate(async u=>{window.bytes=new Uint8Array(await(await fetch(u)).arrayBuffer());await ed.load(bytes.slice(),'d.docx');window.base=bytes.slice();
 window.texts=()=>ed.documentModel.blocks.filter(b=>b.type==='paragraph').map(b=>b.runs.map(r=>r.text||'').join(''));
 window.agent=async(b,re,f)=>{const d=await lib.A.inspectDocx(b);const P=(d.paragraphs||d.blocks).filter(x=>x.type==='paragraph'&&x.runs?.length&&re.test(x.runs[0].text||''));const q=P[0];return (await lib.A.applyDocxEdits(b,[{op:'setRunText',paragraphId:q.id,runIndex:0,text:f(q.runs[0].text)}])).bytes;};
 // one holder (the page): base = what the agent read; mine = editor now; theirs = agent's file
 window.receive=async(theirs)=>{const t=performance.now();const mine=await ed.saveBytes({copy:true});const r=await lib.merge(base,mine,theirs);const t1=performance.now();if(r.status!=='merged')return r;const l=await lib.loadDocx(r.bytes);const t2=performance.now();ed.applyDocumentModel(l.model);base=r.bytes;return {status:r.status,save_merge:Math.round(t1-t),load:Math.round(t2-t1),apply:Math.round(performance.now()-t2)};};},`/f${path(FILES.docx[0])}`);
await p.waitForTimeout(1500);await p.mouse.click(700,355);await p.keyboard.type('PERSON',{delay:15});
console.log('same paragraph as the caret, agent inserts before it:',await p.evaluate(async()=>receive(await agent(base,/^The rate of atm/,t=>'AGENT wrote this. '+t))));
await p.keyboard.type('MORE',{delay:15});await p.waitForTimeout(200);console.log('caret',await p.evaluate(()=>texts().find(t=>t.includes('PERSON'))?.match(/.{5}PERSON.{10}/)?.[0]),await p.evaluate(()=>[ed.canUndo(),texts().join('|').includes('AGENT wrote')]));
await p.keyboard.press('Control+z');await p.waitForTimeout(200);console.log('undo',await p.evaluate(()=>{const x=texts().join('|');return {person:x.includes('PERSON'),agent:x.includes('AGENT wrote')}}));
// new picture written by another program
const z=await JSZip.loadAsync(Buffer.from(await p.evaluate(async()=>Array.from(await ed.saveBytes({copy:true})))));
let d=await z.file('word/document.xml').async('string');const dr=/<w:r>(?:(?!<w:r>).)*?<w:drawing>.*?<\/w:drawing>.*?<\/w:r>/s.exec(d)?.[0];const rel=await z.file('word/_rels/document.xml.rels').async('string');const id=/r:embed="([^"]+)"/.exec(dr)[1];const tgt=new RegExp(`Id="${id}"[^>]*Target="([^"]+)"|Target="([^"]+)"[^>]*Id="${id}"`).exec(rel);const t=(tgt[1]||tgt[2]);
const ext=t.split('.').pop();z.file('word/media/agentnew.'+ext,await z.file('word/'+t).async('nodebuffer'));z.file('word/_rels/document.xml.rels',rel.replace('</Relationships>',`<Relationship Id="rIdAgent1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/agentnew.${ext}"/></Relationships>`));
d=d.replace(/<w:sectPr(?![\s\S]*<w:sectPr)/,`<w:p>${dr.replace(id,'rIdAgent1').replace(/(<wp:docPr[^>]*\bid=")\d+/,'$1987')}</w:p><w:sectPr`);z.file('word/document.xml',d);const nb=await z.generateAsync({type:'nodebuffer'});
console.log('new picture',await p.evaluate(async a=>{const r=await receive(new Uint8Array(a));await new Promise(r=>setTimeout(r,800));const save=await ed.saveBytes({copy:true}).then(b=>b.length,e=>'save failed: '+e.message);return [r,save,ed.documentModel.blocks.slice(-1)[0].runs?.map(r=>Object.keys(r)),log.filter(x=>/error|warn/.test(x[0]))]},Array.from(nb)));
const saved=await p.evaluate(async()=>{try{return Array.from(await ed.saveBytes({copy:true}))}catch(e){return String(e)}});if(Array.isArray(saved)){const q=await JSZip.loadAsync(Buffer.from(saved));console.log('media in the saved file',Object.keys(q.files).filter(f=>/media/.test(f)));}
// same operation, Node engine and editor surface
await p.evaluate(async()=>{await ed.load(bytes.slice(),'d.docx');});await p.waitForTimeout(500);
await p.evaluate(()=>{const i=ed.getTextSelection();ed.focusText({from:1,to:1});});await p.keyboard.type('NEW ');await p.waitForTimeout(200);
const ui=Buffer.from(await p.evaluate(async()=>Array.from(await ed.saveBytes())));const src=read(FILES.docx[0]);const head=(await A.inspectDocx(src)).paragraphs?.[0]??(await A.inspectDocx(src)).blocks[0];
const node=(await A.applyDocxEdits(src,[{op:'setRunText',paragraphId:head.id,runIndex:0,text:'NEW '+head.runs[0].text}])).bytes;
const X=await JSZip.loadAsync(ui),Y=await JSZip.loadAsync(node);for(const f of Object.keys(Y.files)){const a=await X.file(f)?.async('string'),c=await Y.file(f)?.async('string');if(a!==c)console.log('differs',f,a?.length,c?.length);}console.log('compared parts',Object.keys(Y.files).length,Object.keys(X.files).length,'document.xml equal',(await X.file('word/document.xml').async('string'))===(await Y.file('word/document.xml').async('string')));
await b.close();s.close();
