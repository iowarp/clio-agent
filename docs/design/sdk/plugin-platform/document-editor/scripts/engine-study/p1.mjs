import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path} from './files.mjs';
const s=await serve();const {b,p}=await open(`${s.url}/pptx/index.html`);
await p.addStyleTag({content:'#s{display:flex;flex-direction:column}#s>*{display:unset;height:auto}'});
await p.evaluate(async u=>{const x=new Uint8Array(await(await fetch(u)).arrayBuffer());await open_(x);},`/f${path(FILES.pptx[0])}`);await p.waitForTimeout(3000);
console.log(await p.evaluate(()=>{const o=[];const w=(e,d)=>{if(d>7)return;const r=e.getBoundingClientRect();o.push(' '.repeat(d)+e.tagName+'.'+String(e.className).slice(0,50)+' '+[r.x,r.y,r.width,r.height].map(Math.round)+' '+getComputedStyle(e).display);[...e.children].slice(0,6).forEach(c=>w(c,d+1));};w(document.getElementById('s'),0);return o.join('\n');}));
await p.screenshot({path:'surface-pptx.png'});
await b.close();s.close();
