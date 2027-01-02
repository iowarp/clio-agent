import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path} from './files.mjs';
const s=await serve();
for(const [f,file] of [['docx',FILES.docx[0]],['xlsx','vehicle-miles.xlsx'],['pptx',FILES.pptx[0]]]){
 const {b,p}=await open(`${s.url}/${f}/index.html`);try{
 const t=Date.now();await p.evaluate(async([u,f])=>{const x=new Uint8Array(await(await fetch(u)).arrayBuffer());if(f==='pptx')await open_(x);else await ed.load(x,'d.'+f);},[`/f${path(file)}`,f]);
 console.log(f,'loaded ms',Date.now()-t);await p.waitForTimeout(2500);
 if(f==='docx'){await p.evaluate(()=>{const r=ed.getTextSelection();});await p.mouse.dblclick(500,330);console.log(await p.evaluate(()=>[ed.getTextSelection(),ed.getSelectionRange(),ed.getPageCount(),ed.getToolbarProps().bold]));}
 await p.click('#b');await p.waitForTimeout(800);
 if(f==='docx')console.log('bold now',await p.evaluate(()=>ed.getToolbarProps().bold));
 if(f==='xlsx')console.log('B3',await p.evaluate(()=>{const c=ed.workbook.sheets[0].rows.get(2)?.get(1);return [c?.value,c?.formula,ed.getSelection(),ed.canUndo()]}));
 if(f==='pptx')console.log('slides',await p.evaluate(()=>[bb.viewer.getSlideCount(),bb.viewer.canUndo()]));
 await p.screenshot({path:`surface-${f}.png`});
 }catch(e){console.log('ERR',e.message.slice(0,500));await p.screenshot({path:`surface-${f}.png`});}await b.close();}
s.close();
