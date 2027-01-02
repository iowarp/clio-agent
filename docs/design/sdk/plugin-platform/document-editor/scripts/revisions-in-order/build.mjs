import {build} from 'esbuild';import {readFileSync,readdirSync,existsSync,mkdirSync,writeFileSync,statSync} from 'node:fs';import {join,resolve,dirname} from 'node:path';
const S=resolve('../src'),C=join(S,'src/core'),U=join(S,'src/ui'),V=join(S,'viewers/pptx/packages/vanilla');
const imp=JSON.parse(readFileSync(join(C,'package.json'))).imports;
const deps=Object.fromEntries(readdirSync('node_modules').filter(n=>!n.startsWith('.')&&!n.startsWith('@')).map(n=>[n,resolve('node_modules',n)]));
const names=Object.keys(deps);
const raw={name:'raw',setup(b){b.onResolve({filter:/\?raw$/},a=>({path:resolve(a.resolveDir,a.path.replace(/\?raw$/,'')),namespace:'raw'}));b.onLoad({filter:/.*/,namespace:'raw'},a=>({contents:'export default '+JSON.stringify(readFileSync(a.path,'utf8')),loader:'js'}));
 b.onResolve({filter:/^@napi-rs\/canvas$/},()=>({path:'x',namespace:'no'}));b.onLoad({filter:/.*/,namespace:'no'},()=>({contents:'throw 0'}));}};
const entry=process.argv[2];
const r=await build({entryPoints:[entry],bundle:true,splitting:true,format:'esm',platform:'browser',target:'es2022',minify:true,outdir:'out/'+entry.replace(/\W/g,'_'),metafile:true,logLevel:'error',logLimit:12,nodePaths:[resolve('node_modules')],loader:{'.wasm':'binary','.css':'text'},
 tsconfigRaw:{compilerOptions:{useDefineForClassFields:true,strict:true,experimentalDecorators:!!process.env.DEC}},plugins:[raw],
 alias:{...Object.fromEntries(Object.entries(imp).filter(([n,v])=>v.types).map(([n,{types}])=>[n,join(C,types.replace('./dist/','').replace(/\.d\.ts$/,'.ts'))])),'ooxml-core':C,'pptx-viewer-core':join(S,'viewers/pptx/packages/core/src'),'pptx-viewer-shared':join(S,'viewers/pptx/packages/shared/src'),'pptx-viewer-locales':join(S,'viewers/pptx/packages/locales/src'),'ooxml-ui/pptx/dom':join(U,'src/pptx/dom'),'ooxml-ui':join(U,'src')},external:['module','three','ai','jspdf','html2canvas*','gifenc']});
const o=r.metafile.outputs;let t=0;for(const k in o)if(k.endsWith('.js'))t+=o[k].bytes;
const seen=new Set();const w=k=>{if(seen.has(k))return;seen.add(k);for(const i of o[k].imports)if(i.kind==='import-statement'&&o[i.path])w(i.path)};w(Object.keys(o).find(k=>o[k].entryPoint===entry));
let s=0;for(const k of seen)s+=o[k].bytes;console.log(entry,'files',Object.keys(o).length,'all',(t/1e6).toFixed(1),'start',(s/1e6).toFixed(1),'start files',seen.size);
