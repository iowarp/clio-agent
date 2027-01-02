import {serve} from './serve.mjs'; import {open} from './browser.mjs'; import {FILES,path,read} from './files.mjs'; import JSZip from 'jszip';
const s=await serve();for(const pg of ['docx/index.html?full','docxp/index.html']){const {b,p}=await open(`${s.url}/${pg}`);
await p.evaluate(async u=>{window.bytes=new Uint8Array(await(await fetch(u)).arrayBuffer());window.srv={rev:1,bytes:bytes.slice(),saves:0};const file=()=>({name:'d.docx',kind:'docx',rev:srv.rev});
const prov={read:async()=>({file:file(),bytes:srv.bytes.slice()}),save:async(f,b)=>{if(f.rev!==srv.rev)throw Object.assign(new Error('stale'),{stale:true});srv.bytes=b.slice();srv.rev++;srv.saves++;return file();},isConflict:e=>!!e.stale,latest:async()=>file(),sameContent:(a,c)=>a.rev===c.rev,watch:(f,x)=>{window.w=x;x.connection('push');return()=>{}}};
ed.storage=lib.createStorageSession(prov,{file:file(),bytes:bytes.slice()},{live:true}).storage;await ed.load(bytes.slice(),'d.docx');},`/f${path(FILES.docx[0])}`);await p.waitForTimeout(1500);
await p.mouse.click(700,455);await p.keyboard.type('PERSON',{delay:15});
const z=await JSZip.loadAsync(Buffer.from(read(FILES.docx[0])));
let d=await z.file('word/document.xml').async('string');const dr=/<w:r>(?:(?!<w:r>).)*?<w:drawing>.*?<\/w:drawing>.*?<\/w:r>/s.exec(d)[0];const rel=await z.file('word/_rels/document.xml.rels').async('string');const id=/r:embed="([^"]+)"/.exec(dr)[1];const g=new RegExp(`Id="${id}"[^>]*Target="([^"]+)"|Target="([^"]+)"[^>]*Id="${id}"`).exec(rel);const t=g[1]||g[2],ext=t.split('.').pop();
z.file('word/media/agentnew.'+ext,await z.file('word/'+t).async('nodebuffer'));z.file('word/_rels/document.xml.rels',rel.replace('</Relationships>',`<Relationship Id="rIdAgent1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/agentnew.${ext}"/></Relationships>`));
d=d.replace(/<w:sectPr(?![\s\S]*<w:sectPr)/,`<w:p>${dr.replace(id,'rIdAgent1').replace(/(<wp:docPr[^>]*\bid=")\d+/,'$1987')}</w:p><w:sectPr`);z.file('word/document.xml',d);
await p.evaluate(async a=>{srv.bytes=new Uint8Array(a);srv.rev++;await w.check();},Array.from(await z.generateAsync({type:'nodebuffer'})));await p.waitForTimeout(9000);
const q=await JSZip.loadAsync(Buffer.from(await p.evaluate(()=>Array.from(srv.bytes))));const x=await q.file('word/document.xml').async('string');
console.log(pg,'saves',await p.evaluate(()=>srv.saves),'person',x.includes('PERSON'),'drawings',(x.match(/<w:drawing>/g)||[]).length,Object.keys(q.files).filter(f=>/media/.test(f)),JSON.stringify(await p.evaluate(()=>[ed.canUndo(),log.filter(x=>/error|warn|live/.test(x[0])).slice(-2)])));await b.close();}
s.close();
