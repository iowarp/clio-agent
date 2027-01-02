import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path} from './files.mjs';
const s=await serve();const U=`/f${path(FILES.docx[0])}`;
const start=async(q='')=>{const {b,p}=await open(`${s.url}/docx/index.html${q}`);await p.evaluate(async u=>{window.bytes=new Uint8Array(await(await fetch(u)).arrayBuffer());await ed.load(bytes.slice(),'d.docx');
 window.texts=()=>ed.documentModel.blocks.filter(b=>b.type==='paragraph').map(b=>b.runs.map(r=>r.text||'').join(''));
 window.state=()=>({sel:ed.getSelectionRange(),canUndo:ed.canUndo(),dirty:ed.dirty,scroll:[...(function*w(r){for(const e of r.querySelectorAll('*')){if(e.scrollTop>0)yield [e.className||e.tagName,e.scrollTop];if(e.shadowRoot)yield* w(e.shadowRoot);}})(document)],person:texts().join('|').includes('PERSON'),agent:texts().join('|').includes('AGENT')});
 // the agent: a program that only has bytes, through ooxml-core/automation (same code as in Node)
 window.agent=async(b,n,f,o)=>{const d=await lib.A.inspectDocx(b);const P=(d.paragraphs||d.blocks).filter(x=>x.type==='paragraph'&&x.runs?.length&&(x.runs[0].text||'').length>60);const q=P[n];return (await lib.A.applyDocxEdits(b,[{op:'setRunText',paragraphId:q.id,runIndex:0,text:f==='pre'?'AGENT '+q.runs[0].text:q.runs[0].text+' AGENT'}],o)).bytes;};
 },U);await p.waitForTimeout(1500);return {b,p};};
const type=async p=>{await p.mouse.wheel(0,0);await p.mouse.click(700,355);await p.keyboard.type('PERSON',{delay:15});await p.waitForTimeout(200);};
const show=async(p,l)=>console.log(l,JSON.stringify(await p.evaluate(()=>state())));
{console.log('--- A applyDocumentModel');const {b,p}=await start();await type(p);await show(p,'after typing');
 const r=await p.evaluate(async()=>{const t=performance.now();const m=structuredClone(ed.documentModel);const q=m.blocks.filter(b=>b.type==='paragraph'&&b.runs.length&&(b.runs[0].text||'').length>60)[0];q.runs[0].text='AGENT inserted this sentence first. '+q.runs[0].text;log.length=0;ed.applyDocumentModel(m);return [performance.now()-t,log.map(x=>x[0])];});
 console.log('apply ms, events',r);await show(p,'after agent');await p.keyboard.type('MORE',{delay:15});await p.waitForTimeout(150);console.log('typing continues in place',await p.evaluate(()=>texts().find(t=>t.includes('PERSON'))?.match(/.{12}PERSON.{10}/)?.[0]));
 await p.keyboard.press('Control+z');await p.waitForTimeout(200);console.log('after undo',await p.evaluate(()=>{const x=texts().join('|');return {person:/PERSON/.test(x),agentStays:/AGENT/.test(x),more:/MORE/.test(x)}}));await b.close();}
{console.log('--- B replaceContent with bytes');const {b,p}=await start();await type(p);
 const r=await p.evaluate(async()=>{const mine=await ed.saveBytes({copy:true});const t=performance.now();const nb=await agent(mine,0,'pre');const t1=performance.now();await ed.replaceContent(nb);return [Math.round(t1-t),Math.round(performance.now()-t1)];});console.log('tool ms, show ms',r);await show(p,'after');await p.keyboard.type('|');await p.waitForTimeout(150);console.log('where the caret was left',await p.evaluate(()=>texts().find(t=>t.includes('|'))?.match(/.{14}\|.{6}/)?.[0]));
 const q=await p.evaluate(async()=>{const mine=await ed.saveBytes({copy:true});const nb=await agent(mine,1,'pre');window.pend=ed.replaceContent(nb).then(()=>'shown',e=>'refused: '+e.message);return 1;});await p.keyboard.type('Z');console.log('typed while reading ->',await p.evaluate(()=>pend));await b.close();}
{console.log('--- C storage.live: one file held by a server with revisions (full editor)');const {b,p}=await start('?full');await p.addStyleTag({content:'docx-editor::part(title-bar),docx-editor::part(status){display:none}'});await p.evaluate(()=>{ed.showToolbar=false});
 await p.evaluate(async()=>{window.srv={rev:1,bytes:bytes.slice(),saves:[]};let w;const file=()=>({name:'d.docx',kind:'docx',rev:srv.rev});
  const prov={read:async()=>({file:file(),bytes:srv.bytes.slice()}),save:async(f,b)=>{if(f.rev!==srv.rev)throw Object.assign(new Error('stale'),{stale:true});srv.bytes=b.slice();srv.rev++;srv.saves.push([srv.rev,b.length]);return file();},isConflict:e=>!!e.stale,latest:async()=>file(),sameContent:(a,c)=>a.rev===c.rev,watch:(f,x)=>{w=x;x.connection('push');return()=>{w=null};}};
  window.session=lib.createStorageSession(prov,{file:file(),bytes:bytes.slice()},{live:true});
  window.agentWrites=async(n,f)=>{srv.bytes=await agent(srv.bytes,n,f);srv.rev++;await w.check();};console.log('live?',!!session.storage.live);window.haslive=!!session.storage.live;ed.storage=session.storage;await ed.load(bytes.slice(),'d.docx');}).catch(e=>console.log('setup',e.message.slice(0,300)));
 await p.waitForTimeout(1500);console.log('status',await p.evaluate(()=>[haslive,ed.surfaceOnly]),await p.evaluate(()=>log.filter(x=>x[0]==='live-status').slice(-1)));
 await type(p);await show(p,'typed, unsaved');const t=Date.now();await p.evaluate(()=>agentWrites(0,'pre'));
 for(let i=0;i<60;i++){if((await p.evaluate(()=>state())).agent)break;await p.waitForTimeout(100);}console.log('agent edit visible after ms',Date.now()-t);await show(p,'after agent');
 await p.keyboard.type('MORE',{delay:15});await p.waitForTimeout(300);console.log('caret',await p.evaluate(()=>texts().find(t=>t.includes('PERSON'))?.match(/.{5}PERSON.{10}/)?.[0]));
 await p.keyboard.press('Control+z');await p.waitForTimeout(300);await show(p,'undo');
 await p.waitForTimeout(6000);console.log('autosaves by the editor',await p.evaluate(()=>srv.saves),await p.evaluate(()=>log.filter(x=>x[0]==='live-status').slice(-2)));
 console.log('server file has both',await p.evaluate(async()=>{const x=JSON.stringify(await lib.A.inspectDocx(srv.bytes));return [/PERSON/.test(x),/AGENT/.test(x)]}));
 // burst: both at the same time
 const burst=p.evaluate(async()=>{for(let i=0;i<5;i++){await agentWrites(1,'pre');await new Promise(r=>setTimeout(r,250));}});await p.keyboard.type(' typing while the agent writes five times',{delay:60});await burst;await p.waitForTimeout(8000);
 console.log('burst',await p.evaluate(async()=>{const x=JSON.stringify(await lib.A.inspectDocx(srv.bytes));const e=texts().join('|');return {editor:[/typing while the agent writes five times/.test(e),(e.match(/AGENT/g)||[]).length],server:[/typing while the agent writes five times/.test(x),(x.match(/AGENT/g)||[]).length],status:log.filter(x=>x[0]==='live-status').slice(-1)[0],errors:log.filter(x=>x[0]==='document-error')}}));
 await p.screenshot({path:'live-docx.png'});await b.close();}
s.close();
