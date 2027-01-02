import * as a from 'ooxml-core/automation'; 
console.log(Object.keys(a).length, Object.keys(a).join(' '));
for(const k of ['automationTools','docxTools','xlsxTools']) console.log(k, a[k] && (Array.isArray(a[k])? a[k].map(t=>t.name+':'+t.kind).join(' '): Object.entries(a[k]).map(([f,v])=>f+' '+v.length)));
import * as p from 'ooxml-core/pptx/automation'; console.log('pptx', Object.keys(p).length, (p.pptxTools||[]).map?.(t=>t.name).join(' '));
console.log(Object.keys(p).join(' '));
