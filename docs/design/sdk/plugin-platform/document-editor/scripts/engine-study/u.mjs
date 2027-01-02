// what a server can say about a change: comparison functions
import * as D from 'ooxml-core/docx';import * as X from 'ooxml-core/xlsx';import {read,FILES} from './files.mjs';import {readFileSync} from 'node:fs';
const a=await X.loadXlsx(read('vehicle-miles.xlsx')),b=await X.loadXlsx(new Uint8Array(readFileSync('out/vehicle-miles.edited.xlsx')));console.log(X.comparisonText(X.compareWorkbooks(a,b)).slice(0,300));
const r=await D.compareDocuments(read(FILES.docx[0]),new Uint8Array(readFileSync('out/mauna_loa_co2_decadal_report.edited.docx')),{author:'Person'});console.log(Object.keys(r),JSON.stringify({...r,bytes:undefined,model:undefined}).slice(0,400));
