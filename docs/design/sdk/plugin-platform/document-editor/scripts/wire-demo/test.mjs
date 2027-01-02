import {createRequire} from 'module';const r=createRequire('/opt/node-tools/node_modules/');const {chromium}=r('playwright-core');
const b=await chromium.launch({executablePath:'/opt/pw-browsers/chromium'});const p=await b.newPage({viewport:{width:1440,height:900}});
const net=[];p.on('request',q=>{if(!/^(file|data):/.test(q.url()))net.push(q.url())});p.on('pageerror',e=>console.log('ERR',e.stack.slice(0,400)));p.setDefaultTimeout(6000);
const ok=(n,v)=>console.log(v?'ok  ':'FAIL',n);const T=s=>p.locator(s).first().textContent();const C=s=>p.locator(s).first().click();const N=s=>p.locator(s).count();const W=t=>p.waitForTimeout(t);
await p.goto('file:///tmp/claude-0/s/916673350983/scratchpad/doc-ui/demo/index.html');await p.waitForSelector('body[data-ready]');
ok('opens in page view',await N('.doc.page.clio')===2);
/* typing */
await p.locator('#sum').click({position:{x:120,y:8}});await p.keyboard.type('XYZZY ');ok('typed at the caret',(await T('#sum')).includes('XYZZY')&&!(await T('#sum')).startsWith('XYZZY'));
for(let i=0;i<6;i++)await p.keyboard.press('Backspace');ok('deleted',!(await T('#sum')).includes('XYZZY'));
await p.keyboard.type('KEEPME ');await C('[data-act="view:text"]');ok('kept in text view',(await T('#sum')).includes('KEEPME')&&await N('.doc.flow')===1);
await p.keyboard.type('AGAIN');ok('caret kept after switching',(await T('#sum')).includes('KEEPME AGAIN'));
await W(950);await C('[data-act=undo]');ok('toolbox undo',!(await T('#sum')).includes('AGAIN'));await C('[data-act=redo]');ok('redo',(await T('#sum')).includes('KEEPME'));
await C('[data-act="view:print"]');ok('print is white',await N('.doc.page.paper')===2);await C('[data-act="view:page"]');
await p.keyboard.press('Control+End');await p.keyboard.press('Enter');await p.keyboard.type('/');ok('slash menu',await p.locator('#ins').isVisible());await p.keyboard.type('tab');ok('filter',await N('#ins .mr')===1);await C('#ins .mr');ok('table inserted',await N('.ed table')===2);
await C('[data-act=replay]');ok('start over',!(await T('#sum')).includes('KEEPME')&&await N('.ed table')===1);
/* formatting a real selection */
await p.locator('#sum').dblclick({position:{x:140,y:8}});await W(80);ok('bar on a real selection',await p.locator('#fbar').isVisible());
await C('#fbar [data-act="tog:bold"]');ok('bold word',await p.$eval('#sum',e=>!!e.querySelector('[style*="font-weight"],b')));await C('[data-act="sm:color"]');await C('[data-act="fx:color:3"]');ok('colour',await N('#sum [data-c="3"]')===1);await C('[data-act="sm:size"]');await C('[data-act="fx:size:18"]');ok('size',await N('#sum [data-z="18"]')>=1);await C('[data-act="sm:font"]');await C('[data-act="fx:font:Arial"]');ok('font',await N('#sum [data-f="Arial"]')>=1);
await C('[data-act="sm:style"]');await C('[data-act="fx:style:Heading 2"]');ok('turn into',await N('#sum.as-2')===1);await C('[data-act="sm:more"]');await C('[data-act="fx:clear"]');ok('clear',await N('#sum [data-c="3"][style*="color"]')===0);
await p.keyboard.press('Control+z');ok('ctrl z',await N('#sum [data-c="3"]')===1);await C('#fbar [data-act=ask]');ok('ask',await N('.comp .ref')===1);await C('[data-act=replay]');
await C('.toolbox [data-act="blk:Bulleted list"]');await p.locator('#met').click({position:{x:60,y:8}});await C('.toolbox [data-act="blk:Bulleted list"]');ok('bullet from toolbox',await N('#met.as-b')===1);
/* states */
await p.mouse.move(1050,600);await p.mouse.wheel(0,300);await W(250);await p.mouse.wheel(0,60);await W(250);ok('folds',await N('.toolwrap.fold')===1);await p.mouse.wheel(0,-600);await W(250);ok('unfolds',await N('.toolwrap.fold')===0);
await C('[data-act="state:live"]');ok('stop control',await N('.stop')===2&&!/Stop/.test(await T('#lcard')));await p.waitForSelector('#lcard .pri',{timeout:15000});await C('#lcard [data-act=revert]');ok('reverted',await N('#live')===0);
await C('[data-act="state:knows"]');await C('.sees summary');ok('edits open',await p.locator('.sees ul').isVisible()&&await N('.sees li')===3);
await C('[data-act="state:both"]');await C('[data-act="alt:use"]');ok('use clio',(await T('#sen')).includes('cannot be told apart'));await C('[data-act=undo]');ok('undo brings mine back',(await T('#sen')).includes('did not rise'));
await C('[data-act="state:review"]');await p.locator('#met').click({position:{x:60,y:8}});await p.keyboard.type('MINE ');await C('#rcard [data-act=keep]');ok('keep with my edit kept',(await T('#met')).includes('MINE')&&(await T('.cnt')).includes('of 2'));
await C('[data-act="state:comment"]');await p.locator('.rep .askin').fill('Use that');await C('[data-act=reply]');ok('reply',await N('.cm')===3);
await C('[data-act="state:theirs"]');ok('quiet line',await p.locator('.only').isVisible());await C('.only');ok('header shows',await p.locator('.phd').isVisible());
/* slides */
await C('[data-act="fmt:slides"]');await p.locator('#sbox h2').click();await p.keyboard.press('End');await p.keyboard.type(' ABC');ok('slide typed',(await T('#sbox h2')).endsWith('ABC')&&(await T('.strip2 .cur h2')).endsWith('ABC'));await C('[data-act="slide:0"]');await C('[data-act="slide:1"]');ok('slide kept',(await T('#sbox h2')).endsWith('ABC'));await C('[data-act=undo]');ok('slide undo',!(await T('#sbox h2')).endsWith('ABC'));
await C('[data-act="state:words"]');await C('#fbar [data-act="tog:bold"]');ok('words bold',await N('#sbox #shp span[style*="bold"], #sbox #wrd [style*="bold"]')>=1);await C('[data-act="sm:align"]');await C('[data-act="fx:align:center"]');ok('whole box',await p.$eval('#sbox #shp',e=>e.style.textAlign==='center'));
await C('[data-act="state:shape"]');await C('#fbar [data-act="tog:italic"]');ok('box italic',await p.$eval('#sbox #shp',e=>e.style.fontStyle==='italic'));await C('[data-act="state:rest"]');await C('.present');ok('present',await N('.pres')===1);await p.keyboard.press('Escape');
/* sheet */
await C('[data-act="fmt:sheet"]');await C('#B12');await p.keyboard.type('=C8-C7');await p.keyboard.press('Enter');ok('formula',(await T('#B12'))==='0.17');await C('#C8');await p.keyboard.type('3');await p.keyboard.press('Enter');ok('recalculates',(await T('#B12'))==='0.57');await C('[data-act=undo]');ok('cell undo',(await T('#C8'))==='2.60');
await C('#C9');await C('[data-act="tm:fn"]');await C('[data-act="fnc:AVERAGE"]');await p.keyboard.press('Enter');ok('average',(await T('#C9'))==='1.76');await C('#ff');await p.keyboard.press('Control+a');await p.keyboard.type('42');await p.keyboard.press('Enter');await W(50);ok('formula line',(await T('#C10'))==='42.00'||(await T('#C10'))==='42');await C('#C9');await p.keyboard.press('Delete');ok('delete',(await T('#C9'))==='');
await C('[data-act="state:live"]');await p.waitForSelector('#lcard .pri',{timeout:15000});ok('column',(await T('#G8'))==='+0.17');
ok('no network',!net.length);ok('named buttons',await p.evaluate(()=>[...document.querySelectorAll('button')].every(b=>b.getAttribute('aria-label')||b.textContent.trim())));
await b.close();
