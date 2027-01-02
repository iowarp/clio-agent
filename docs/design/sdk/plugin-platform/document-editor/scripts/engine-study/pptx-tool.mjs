import {pptxTools} from 'ooxml-core/pptx/automation';import {FILES,read} from './files.mjs';import {PptxHandler} from 'ooxml-core/pptx';import JSZip from 'jszip';
const T=n=>pptxTools.find(t=>t.name===n);const b=read(FILES.pptx[0]);const r=await T('update_element').run(b,{slideIndex:1,elementId:'ppt/slides/slide2.xml-shape-2',text:'AGENT TEXT'});
const h=new PptxHandler();const d=await h.load(r.bytes.slice().buffer);console.log(d.slides[1].elements[2].text,JSON.stringify(d.slides[1].elements[2].textSegments?.map(s=>s.text)));
const z=await JSZip.loadAsync(r.bytes);const x=await z.file('ppt/slides/slide2.xml').async('string');console.log(x.match(/<p:sp>.*?<\/p:sp>/gs)[2].slice(0,900));
const o=await (await JSZip.loadAsync(b)).file('ppt/slides/slide2.xml').async('string');console.log('ORIG',o.match(/<p:sp>.*?<\/p:sp>/gs)[2].slice(0,900));
