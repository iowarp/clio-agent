import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path} from './files.mjs';
const s=await serve();const {b,p}=await open(`${s.url}/docx/index.html?full`);
await p.evaluate(async u=>{const x=new Uint8Array(await(await fetch(u)).arrayBuffer());ed.showToolbar=false;await ed.load(x,'d.docx');},`/f${path(FILES.docx[0])}`);await p.waitForTimeout(1500);
console.log(await p.evaluate(()=>{const o=[];const w=(e,d)=>{if(d>3)return;const r=e.getBoundingClientRect();if(r.height)o.push(' '.repeat(d)+e.tagName+'.'+String(e.className).slice(0,50)+'['+(e.getAttribute('part')||'')+'] '+[r.x,r.y,r.width,r.height].map(Math.round));[...e.children].forEach(c=>w(c,d+1));};[...ed.shadowRoot.children].forEach(c=>w(c,0));return o.join('\n')}));
await p.screenshot({path:'out/full-no-ribbon.png'});
await p.evaluate(()=>{const st=new CSSStyleSheet();window.hid=[...ed.shadowRoot.querySelectorAll('office-ui-title-bar,office-ui-status-bar,.dve-title-bar,.dve-status-bar')].map(e=>{e.style.display='none';return e.tagName+'.'+e.className;});});console.log(await p.evaluate(()=>hid));await p.waitForTimeout(300);await p.screenshot({path:'out/full-hidden.png'});
await b.close();s.close();
