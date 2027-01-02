import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path} from './files.mjs';
const s=await serve();const {b,p}=await open(`${s.url}/pptx/index.html`);
await p.evaluate(async u=>{const h=document.getElementById('s');h.style.cssText='flex:1;display:flex;min-height:0;position:relative';h.innerHTML='<div id=rail style="width:190px;overflow:auto"></div><div id=cv style="flex:1;position:relative"></div>';h.id='s0';document.getElementById('cv').id='s';const x=new Uint8Array(await(await fetch(u)).arrayBuffer());await open_(x);bb.mountSlidesPane(document.getElementById('rail'));},`/f${path(FILES.pptx[0])}`);await p.waitForTimeout(2000);
await p.click('#b');await p.waitForTimeout(500);await p.evaluate(()=>bb.viewer.goToSlide(1));await p.waitForTimeout(1200);
await p.locator('#s .pptxv-stage .pptxv-element',{hasText:'The record'}).first().dblclick();await p.keyboard.press('End');await p.keyboard.type(' (typed here)');await p.waitForTimeout(400);await p.screenshot({path:'surface-pptx.png'});
console.log(await p.evaluate(()=>[bb.viewer.getSlideCount(),getComputedStyle(document.querySelector('.pptxv')).fontFamily.slice(0,60)]));
await b.close();s.close();
