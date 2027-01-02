import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {path,read} from './files.mjs';import * as A from 'ooxml-core/automation';import JSZip from 'jszip';
const s=await serve();const {b,p}=await open(`${s.url}/xlsx/index.html`);
await p.evaluate(async u=>{window.bytes=new Uint8Array(await(await fetch(u)).arrayBuffer());window.srv={rev:1,bytes:bytes.slice(),saves:[]};window.w=undefined;const file=()=>({name:'d.xlsx',kind:'xlsx',rev:srv.rev});
 const prov={read:async()=>({file:file(),bytes:srv.bytes.slice()}),save:async(f,b)=>{if(f.rev!==srv.rev)throw Object.assign(new Error('stale'),{stale:true});srv.bytes=b.slice();srv.rev++;srv.saves.push(srv.rev);return file();},isConflict:e=>!!e.stale,latest:async()=>file(),sameContent:(a,c)=>a.rev===c.rev,watch:(f,x)=>{w=x;x.connection('push');return()=>{w=null}}};
 window.session=lib.createStorageSession(prov,{file:file(),bytes:bytes.slice()},{live:true});ed.storage=session.storage;await ed.load(bytes.slice(),'d.xlsx');
 window.cell=(r,c)=>ed.workbook.sheets[0].rows.get(r)?.get(c)?.value;
 window.agentSet=async(a,i)=>{const t=lib.A.xlsxTools.find(t=>t.name==='xlsx_set_cells');srv.bytes=(await t.run(srv.bytes,{sheetIndex:0,cells:[{address:a,input:i}]})).bytes;srv.rev++;await w.check();};},`/f${path('vehicle-miles.xlsx')}`);
await p.waitForTimeout(1500);console.log('surface only',await p.evaluate(()=>[ed.surfaceOnly,!!w,JSON.stringify(log.filter(x=>x[0]==='live-status').slice(-1)[0])]));
// person types a value
await p.evaluate(()=>{ed.select('C13');ed.focusGrid();});await p.keyboard.type('999');await p.keyboard.press('Enter');await p.waitForTimeout(100);
console.log('person',await p.evaluate(()=>[cell(12,2),ed.getSelection(),ed.canUndo(),cell(18,2)]));
let t=Date.now();await p.evaluate(()=>agentSet('D13','555'));for(let i=0;i<80;i++){if(await p.evaluate(()=>cell(12,3))===555)break;await p.waitForTimeout(100);}
console.log('agent cell visible ms',Date.now()-t,await p.evaluate(()=>({c13:cell(12,2),d13:cell(12,3),sel:ed.getSelection(),undo:ed.canUndo(),total:cell(18,3)})));
// person is in the middle of typing in a cell while the agent writes
await p.evaluate(()=>{ed.select('C15');ed.focusGrid();});await p.keyboard.type('12');const w1=p.evaluate(()=>agentSet('D15','777'));await p.waitForTimeout(1500);console.log('while a cell is being typed',await p.evaluate(()=>[cell(14,3),ed.getToolbarProps().editing]));await p.keyboard.type('34');await p.keyboard.press('Enter');await w1;await p.waitForTimeout(5000);
console.log('after',await p.evaluate(()=>({c15:cell(14,2),d15:cell(14,3)})));
await p.evaluate(()=>ed.undo());await p.waitForTimeout(300);console.log('undo takes back only the person',await p.evaluate(()=>({c15:cell(14,2),d15:cell(14,3)})));
await p.waitForTimeout(5000);console.log('autosaves',await p.evaluate(()=>srv.saves),await p.evaluate(()=>JSON.stringify(log.filter(x=>x[0]==='live-status').slice(-1)[0])));
// same cell
await p.evaluate(()=>{ed.select('C17');ed.focusGrid();});await p.keyboard.type('1');await p.keyboard.press('Enter');await p.evaluate(()=>agentSet('C17','2'));await p.waitForTimeout(5000);console.log('same cell',await p.evaluate(()=>[cell(16,2),JSON.stringify(log.filter(x=>x[0]==='live-status').slice(-1)[0]),srv.saves]));
console.log('errors',await p.evaluate(()=>log.filter(x=>/error/.test(x[0]))));await p.screenshot({path:'live-xlsx.png'});
// same op in Node and editor
await p.evaluate(async()=>{ed.storage=undefined;await ed.load(bytes.slice(),'d.xlsx');ed.select('C13');ed.focusGrid();});await p.keyboard.type('999');await p.keyboard.press('Enter');
const ui=await JSZip.loadAsync(Buffer.from(await p.evaluate(async()=>Array.from(await ed.saveBytes()))));const n=await JSZip.loadAsync((await A.xlsxTools.find(t=>t.name==='xlsx_set_cells').run(read('vehicle-miles.xlsx'),{sheetIndex:0,cells:[{address:'C13',input:'999'}]})).bytes);
for(const f of Object.keys(n.files)){const a=await ui.file(f)?.async('string'),c=await n.file(f)?.async('string');if(a!==c)console.log('differs',f,a?.length,c?.length);}console.log('parts',Object.keys(n.files).length,Object.keys(ui.files).length);
await b.close();s.close();
