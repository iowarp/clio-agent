import {serve} from './serve.mjs';import {open} from './browser.mjs';import {FILES,path} from './files.mjs';import {HOST,PRINT,WORD,FILTER,MAP} from './theme-css.mjs';import {writeFileSync} from 'node:fs';
const s=await serve();for(const [w,mode] of [[700,'map'],[390,'map'],[700,'filter'],[1100,'map']]){const {b,p}=await open(`${s.url}/docx/index.html`);await p.setViewportSize({width:w,height:w===1100?850:1000});const st=await p.addStyleTag({content:HOST});
await p.evaluate(async u=>{const x=new Uint8Array(await(await fetch(u)).arrayBuffer());await ed.load(x,'d.docx');ed.setView('web');},`/f${path(FILES.docx[0])}`);await p.waitForTimeout(900);
await p.evaluate(()=>ed.getStatusProps().onZoomChange(100));await p.waitForTimeout(300);
await p.evaluate(([css,map,mode])=>{eval(map);const c=new CSSStyleSheet(),m=new CSSStyleSheet();c.replaceSync(css);window.themed=[c,m];window.recolour=()=>m.replaceSync(colourMap(ed.shadowRoot));if(mode==='map')recolour();ed.shadowRoot.adoptedStyleSheets=[...ed.shadowRoot.adoptedStyleSheets,c,m];window.rules=m.cssRules.length;},[mode==='map'?WORD:FILTER,MAP,mode]);await p.waitForTimeout(300);
console.log(w,mode,'view',await p.evaluate(()=>[ed.getView(),ed.getZoom(),rules]),'overflow x',await p.evaluate(()=>{const c=ed.shadowRoot.querySelector('.dve-canvas');return [c.scrollWidth,c.clientWidth]}));
const box=await p.evaluate(()=>{const e=[...ed.shadowRoot.querySelectorAll('.ProseMirror p')].find(e=>/^The rate/.test(e.textContent));const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height]});
await p.mouse.move(box[0]+5,box[1]+10);await p.mouse.down();await p.mouse.move(box[0]+Math.min(box[2]-20,300),box[1]+30,{steps:6});await p.mouse.up();await p.waitForTimeout(200);
if(w===390)await p.evaluate(()=>{});await p.screenshot({path:`flow-word-${w}${mode==='map'?'':'-'+mode}.png`});
if(w===700&&mode==='map'){await p.evaluate(()=>{const c=ed.shadowRoot.querySelector('.dve-canvas');c.scrollTop=620});await p.waitForTimeout(200);await p.screenshot({path:'flow-word-700-table.png'});
 // print view: our colours off, pages white, surround dark
 await p.evaluate(()=>{themed[0].disabled=true;themed[1].disabled=true;ed.setView('print')});await st.evaluate((e,c)=>{e.textContent=c},PRINT);await p.setViewportSize({width:1000,height:850});await p.waitForTimeout(900);await p.screenshot({path:'print-word.png'});console.log('pages',await p.evaluate(()=>[ed.getView(),ed.getPageCount(),getComputedStyle(ed.shadowRoot.querySelector('.dve-print-page,.dve-paper')).backgroundColor]));
 const before=await p.evaluate(async()=>{const a=await ed.saveBytes();return [a.length,ed.dirty]});console.log('never edited: bytes, dirty',before);}
await b.close();}
s.close();
