import {registerDocxEditor} from 'ooxml-ui/docx';import {runWordAction} from '../src/src/ui/src/docx/building-blocks';import {createStorageSession} from 'ooxml-core/embedding';import * as A from 'ooxml-core/automation';import {mergeDocxSnapshots} from 'ooxml-core/docx';
registerDocxEditor();(window as any).lib={createStorageSession,runWordAction,A,merge:mergeDocxSnapshots};
const e:any=document.createElement('docx-editor');if(location.search.includes('bare'))e.surfaceOnly=true;e.googleFonts=false;document.getElementById('s')!.append(e);(window as any).ed=e;(window as any).ready=true;
