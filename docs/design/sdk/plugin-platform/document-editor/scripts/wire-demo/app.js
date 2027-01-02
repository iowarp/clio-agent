'use strict';
/* CLIO wire demo. Fixed sample content, scripted interactions. Nothing is saved or sent. */
const Q=new URLSearchParams(location.search||location.hash.slice(1));
const small=()=>innerWidth<=600;
const S={fmt:Q.get('fmt')||'doc',state:Q.get('state')||'rest',w:Q.get('w')||'docked',theme:Q.get('theme')||'dark',
  ab:{review:'A',strip:'A'},hold:Q.get('hold'),menu:Q.get('menu'),ask:false,slide:1,
  ch:{},cur:0,ver:5,verFilter:'all',live:0,resolved:false,replies:[],fx:{},cell:'C8',notes:false,tm:null,sm:null,fold:false,view:null,sel:null,slash:false,alt:null,cells:{},editing:null,open:!!Q.get('open')};
for(const k of Object.keys(S.ab)) if(Q.get(k)) S.ab[k]=Q.get(k);
if(small()) S.w='phone';
const forced=Q.get('view');
S.view=forced||(S.w==='phone'?'text':'page');
const ic=(n,c='')=>`<svg class="ic ${c}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const esc=s=>s.replace(/"/g,'&quot;');
const B=(i,label,act,o={})=>`<button class="ib ${o.c||''}" data-act="${act}" aria-label="${esc(label)}" title="${esc(label)}${o.k?' ('+o.k+')':''}"${o.p!=null?` aria-pressed="${o.p}"`:''}${o.x!=null?` aria-expanded="${o.x}"`:''}>${i?ic(i):''}${o.t||''}${o.caret?ic('chevron-down','car'):''}</button>`;
const T=(label,act,o={})=>`<button class="tb ${o.c||''}" data-act="${act}"${o.x!=null?` aria-expanded="${o.x}"`:''}>${o.i?ic(o.i):''}<span>${label}</span>${o.caret?ic('chevron-down','car'):''}</button>`;
const AG=(c='')=>`<span class="agent ${c}" aria-hidden="true">${LOGO}</span>`;
const STOP=(l='Stop')=>`<button class="stop" data-act="stop" aria-label="${l}" title="${l}">${ic('square')}</button>`;
const YOU=(c='')=>`<span class="you ${c}" aria-hidden="true">${ic('user-round')}</span>`;
const CO2='CO<sub>2</sub>';

/* ---------- the states, their captions and the A/B choices ---------- */
const FMT={doc:{n:'Document',file:'mauna_loa_co2_decadal_report.docx',i:'file-text'},
  slides:{n:'Slides',file:'mauna-loa-co2-talk.pptx',i:'presentation'},
  sheet:{n:'Sheet',file:'co2_decadal_rates.xlsx',i:'file-spreadsheet'}};
const CH={
 review:['Reviewing',['On the page','One change at a time, where it is. Keeps the text wide; you step through with the arrows at the top.'],['In a list','All changes beside the text, to keep or revert in any order. Overview first; takes width from the text.']],
 strip:['Slide strip when docked',['Below the slide','The slide uses the whole panel width.'],['At the left','The familiar place; the slide becomes about a fifth smaller.']]};
const ST={
 doc:[['rest','Page view','The document as its pages, with its own fonts, margins and breaks, on CLIO’s surface and in CLIO’s text colour. Click anywhere and type.'],
  ['text','Text view','The same document as flowing text in CLIO’s reading font, as wide as the panel. Click anywhere and type.'],
  ['print','Print view','For checking what comes out of the printer. The only white one.'],
  ['scroll','Scrolled','Scroll down and the toolbox folds to a small tab, out of the way. Scroll up or click the tab and it returns.'],
  ['select','Selection','Select any words and the bar comes to them. Everything in it works here: turn into, font, size, bold, colour, highlight, link.'],
  ['insert','Insert','“/” on an empty line opens this list. Keep typing to filter it.'],
  ['live','CLIO writing','You type in Summary while CLIO works in Method. Its sentences land when you pause, then you keep or revert.'],
  ['knows','You edited, then asked','CLIO is told what you changed since it last read the file. Click the quiet line under your message to see the changes.'],
  ['both','You both changed it','You rewrote a sentence CLIO also wanted to change. Your words stay; CLIO’s version waits beside them.'],
  ['review','Review','Every change says who made it and which message asked for it. Keep or revert each one.','review'],
  ['comment','Comment','A question on one sentence, and CLIO’s answer in the same thread.'],
  ['history','Versions','Every version says whether you or CLIO made it. Opening one shows what it changed.'],
  ['menus','Menus','One download control with its other formats; opening elsewhere is separate; everything else is once in More.'],
  ['theirs','Someone else’s file','A file that came with a page header and footer. Text view says so in one quiet line; Page and Print views show them.']],
 slides:[['rest','At rest','The slide keeps its own design. Click any text and type. The toolbox, strip and notes around it are CLIO’s.','strip'],
  ['shape','Box selected','The box is selected, so everything in the bar changes the whole box.'],
  ['words','Words selected','Inside a box: bold, italic and underline change the words you chose. Font, size, colour and alignment belong to the whole box.'],
  ['notes','Speaker notes','Notes open under the slide, at reading size.'],
  ['live','CLIO adding a slide','The slide fills in piece by piece while you work on others. If you are typing in a text box, its change lands when you leave the box.'],
  ['present','Present','Starts from the slide you are on. Arrow keys move, Esc leaves.']],
 sheet:[['rest','Grid view','The default: the sheet in CLIO’s own type and colours. Click a cell and type, or double-click to change it; formulas such as =C8-C7 work.'],
  ['print','Print view','The sheet as it prints, over white, with the file’s own font and no grid letters.'],
  ['range','Range selected','The same bar, with number format, cell colour and alignment. The average and spread show at the bottom.'],
  ['live','CLIO filling a column','Each value arrives in its cell. The column header says who is filling it; the top line shows the formula.'],
  ['chart','Chart from CLIO','Charts are made by asking CLIO. The chart names its cells and keeps its own white background, as in the file.']]};
const st=()=>ST[S.fmt].find(x=>x[0]===S.state)||ST[S.fmt][0];
const phone=()=>S.w==='phone', full=()=>S.w==='full';

function demoStrip(){
  const s=st(),c=s[3]&&CH[s[3]];
  if(small()) return `<div class="strip sm"><select aria-label="Demo state" data-sel>${Object.keys(ST).map(f=>`<optgroup label="${FMT[f].n}">${ST[f].map(x=>`<option value="${f}/${x[0]}" ${f===S.fmt&&x[0]===S.state?'selected':''}>${FMT[f].n}: ${x[1]}</option>`).join('')}</optgroup>`).join('')}</select>${c?`<span class="seg">${['A','B'].map(k=>`<button data-act="ab:${s[3]}:${k}" aria-pressed="${S.ab[s[3]]===k}">${k}</button>`).join('')}</span>`:''}<button class="sbtn" data-act="theme">${S.theme==='dark'?'Light':'Dark'}</button></div>`;
  return `<div class="strip"><div class="sr"><b>Demo states</b><span class="seg">${Object.keys(FMT).map(f=>`<button data-act="fmt:${f}" aria-pressed="${S.fmt===f}">${FMT[f].n}</button>`).join('')}</span><span class="cap">${c?'':s[2]}</span>${c?`<span class="q">${c[0]}:</span><span class="seg ab">${['A','B'].map((k,i)=>`<button data-act="ab:${s[3]}:${k}" aria-pressed="${S.ab[s[3]]===k}"><em>${k}</em>${c[i+1][0]}</button>`).join('')}</span><span class="cap">${c[S.ab[s[3]]==='A'?1:2][1]}</span>`:''}
  <span class="sp"></span><button class="sbtn" data-act="replay">${s[0]==='live'?'Play again':'Start over'}</button><span class="seg">${[['docked','Docked'],['full','Full'],['phone','Phone']].map(x=>`<button data-act="w:${x[0]}" aria-pressed="${S.w===x[0]}">${x[1]}</button>`).join('')}</span><button class="sbtn" data-act="theme">${S.theme==='dark'?'Light':'Dark'}</button></div>
  <div class="sr r2"><span class="states">${ST[S.fmt].map(x=>`<button data-act="state:${x[0]}" aria-pressed="${x[0]===s[0]}">${x[1]}${x[3]?'<i>A/B</i>':''}</button>`).join('')}</span></div></div>`;
}

/* ---------- conversation ---------- */
const bubble=t=>`<div class="bub">${t}</div>`;
const say=t=>`<div class="say">${t}</div>`;
const step=(i,t,sub,act='',run=false)=>`<button class="step" data-act="${act}">${run?ic('loader-circle','spin'):ic(i)}<span><b>${t}</b>${sub?`<small>${sub}</small>`:''}</span>${ic('chevron-right','car')}</button>`;
const foot=(d,t)=>`<div class="foot"><span>${d}</span><span class="sp"></span>${['thumbs-up','bookmark','git-fork','copy'].map(x=>ic(x)).join('')}<span>${t}</span></div>`;
const fileName=()=>S.fmt==='doc'&&S.state==='theirs'?'site_change_notes_from_dana.docx':FMT[S.fmt].file;
const chip=()=>`<button class="chip" data-act="state:rest">${ic(FMT[S.fmt].i)}${fileName()}</button>`;
/* what the person changed since CLIO last read the file: a fact under their message, closed until opened */
const EDITS={knows:[['Summary','Growth in the 2000s and 2010s was <del>clearly</del> faster than in the decades before.'],['Method','…the monthly deseasonalized CO₂ series <del>(column “deseasonalized”, ppm)</del> and fitted…'],['Caveats','One site, with no comparison to emissions or other stations<ins>, and no claim about causes</ins>.']],
 both:[['Summary','<del>The one pause is the 1990s (1.58 ppm/yr), which is statistically indistinguishable from the 1980s (1.61 ppm/yr).</del> <ins>The 1990s did not rise, but the step down from the 1980s is smaller than the uncertainty.</ins>']]};
const sees=()=>{const e=EDITS[S.state],n=e.length;return `<details class="sees" ${S.open?'open':''}><summary>${ic('pencil')}<span>CLIO sees your ${n>1?n+' edits':'edit'} to this report since it last read it</span>${ic('chevron-right','car')}</summary><ul>${e.map(x=>`<li><b>${x[0]}</b><p>${x[1]}</p></li>`).join('')}</ul></details>`;};
function convo(){
  const f=S.fmt,s=S.state;let m='';
  if(f==='doc'){
    m=bubble(`Write a short report on how fast ${CO2} at Mauna Loa has risen since 1960, decade by decade.`)
     +say(`<p>The report is ready. The rate rises in every decade but one: from 0.81 ppm per year in the 1960s to about 2.6 in the 2020s.</p><ul><li><b>1990s:</b> 1.58 ppm/yr, no different from the 1980s within the uncertainty.</li><li><b>2020s:</b> the decade is unfinished, and its interval is the widest.</li></ul>`)+chip()+foot('2m 6s','10:30 PM');
    if(s==='live') m+=bubble('In the method, say what happens if we leave out November 2026.')+step('file-text',S.live===2?'Added two sentences to Method':'Writing in Method',FMT.doc.file,'jump',S.live!==2)+(S.live===2?say('<p>Without November the 2020s slope is 2.608 instead of 2.615 ppm per year, so the last point does not carry the result.</p>'):'');
    if(s==='review') m+=bubble('Put the uncertainty beside the 2020s number, and say what happens without November 2026.')+say('<p>I made three changes in the report: the uncertainty in Summary, the November check in Method, and a caption that now says where the intervals come from.</p>')+step('file-text',`${openCh().length} changes to review`,FMT.doc.file,'jump')+foot('41s','10:34 PM');
    if(s==='knows') m+=bubble('Put the uncertainty beside the 2020s number.')+sees()+step('file-text','Changed one number in Summary',FMT.doc.file,'jump')+say('<p>Summary now says 2.60 ± 0.24 ppm per year. I worked from your version of the text.</p>')+foot('12s','10:47 PM');
    if(s==='both') m+=bubble('Tighten the Summary a little.')+sees()+step('file-text','Read Summary again; one sentence left as you wrote it',FMT.doc.file,'jump')+say('<p>You rewrote the sentence about the 1990s while I was working, so yours stays. My version is beside it if you want it.</p>')+foot('15s','10:49 PM');
    if(s==='theirs') m=bubble('Dana sent me this. Open it, please.')+say('<p>It is open. It covers the months when the measurements came from Maunakea.</p>')+chip()+foot('4s','11:02 PM');
    if(s==='comment') m+=`<div class="from">${ic('message-square')}<span>Comment on “The one pause is the 1990s…”</span></div>`+bubble('Is the 1990s pause real, or just noise?')+say('<p>I answered in the thread. The two intervals overlap, so the data cannot tell the decades apart.</p>')+foot('18s','10:41 PM');
  }else if(f==='slides'){
    m=bubble('Make a five-slide talk for students from the Mauna Loa record.')+say(`<p>The talk is ready: the record, how fast it rises, the same rise as a stopwatch, and what the data leaves out. Each slide has speaker notes.</p><ul><li><b>Partial years:</b> I left 2026 out of the yearly rises.</li><li><b>My own yearly rise:</b> it will not match NOAA’s published rate exactly.</li></ul>`)+chip()+foot('2m 46s','10:35 PM');
    if(s==='live') m+=bubble('Add a slide on where the measurements were taken, before the last one.')+step('presentation',S.live===2?'Added slide 5':'Adding slide 5','Where the numbers were measured','jump',S.live!==2)+(S.live===2?say('<p>The slide shows the four periods and the seven months at Maunakea after the eruption.</p>'):'');
  }else{
    m=bubble('Put the decade rates in a workbook, with live formulas.')+say('<p>The workbook has the seven decade rates with their 95% intervals. Each rate is a formula over the <b>annual</b> tab, so it follows the data.</p>')+chip()+foot('1m 12s','10:52 PM');
    if(s==='live') m+=bubble('Add how much each decade’s rate changed from the one before.')+step('file-spreadsheet',S.live===2?'Filled column G':'Filling column G','Rates by decade, G3:G8','jump',S.live!==2)+(S.live===2?say('<p>The largest step was into the 2000s, +0.46. The 1990s is the only decade that slowed, by 0.03, which is inside the uncertainty.</p>'):'');
    if(s==='chart') m+=bubble('Chart the rates with their uncertainty.')+step('chart-column','Made a chart','From A2:D8','jump')+say('<p>The bars are the rates and the whiskers are the 95% intervals. The 2020s bar is lighter because the decade is unfinished.</p>')+foot('9s','10:58 PM');
  }
  return `<section class="convo" aria-label="Conversation"><header class="chead">${ic('panel-left')}<span class="ws">${ic('globe','gr')}Mauna Loa</span>${ic('chevron-right','car')}<b>${f==='doc'?(s==='theirs'?'Notes from Dana':'CO2 decadal growth report'):f==='slides'?'CO2 talk for students':'Decade rates workbook'}</b>${ic('chevron-down','car')}<span class="sp"></span>${ic('panel-right')}${ic('ellipsis')}</header>
  <div class="msgs">${m}</div><div class="comp ${S.ask?'on':''}"><div class="ph">${S.ask?`<span class="ref">${ic('at-sign')}${{doc:s==='select'?'Summary, sentence 2':'This document',slides:s==='shape'||s==='words'?'Slide 1, 427 ppm':'This deck',sheet:s==='range'?'C2:C8':s==='chart'?'Growth rate chart':'This sheet'}[f]}</span> <span class="caret me"></span>`:'Reply'}</div><div class="cb">${ic('plus')}${ic('at-sign')}${ic('history')}<span class="sp"></span><span class="model">sonnet 5.5</span>${ic('mic')}${s==='live'&&S.live<2?STOP():`<span class="send">${ic('arrow-up')}</span>`}</div></div></section>`;
}

/* ---------- panel toolbar: the same for all three formats ---------- */
const openCh=()=>[1,2,3].filter(i=>!S.ch[i]);
function status(){
  if(S.state==='live'&&S.live!==2&&S.live<3) return `<button class="stat ag" data-act="jump" aria-live="polite">${AG()}CLIO is ${S.fmt==='doc'?'writing in Method':S.fmt==='slides'?'adding slide 5':'filling column G'}</button>`;
  if(S.state==='live') return `<button class="stat ag" data-act="jump">${AG()}${S.live>2?'Saved just now':'1 change to review'}</button>`;
  if(S.state==='review'&&openCh().length) return `<button class="stat ag" data-act="jump">${AG()}${openCh().length} change${openCh().length>1?'s':''} to review</button>`;
  if(S.state==='knows') return `<button class="stat ag" data-act="jump">${AG()}1 change to review</button>`;
  return `<button class="stat" data-act="state:history" title="See versions">Saved ${S.fmt==='doc'?'10:31 PM':S.fmt==='slides'?'10:36 PM':'10:55 PM'}</button>`;
}
const row=(i,l,o={})=>o.sep?'<hr>':`<button class="mr ${o.on?'on':''}" role="menuitem" data-act="${o.a||'close'}">${i?ic(i):'<span class="ic"></span>'}<span class="ml">${l}${o.d?`<small>${o.d}</small>`:''}</span>${o.sub?ic('chevron-right','car'):o.k?`<kbd>${o.k}</kbd>`:''}</button>`;
const MENUS={
 download:()=>`<div class="mt">Download</div>${row('download','Original',{d:{doc:'Word document (.docx)',slides:'PowerPoint deck (.pptx)',sheet:'Excel workbook (.xlsx)'}[S.fmt],on:1})}<hr><div class="mt">Export to</div>${row('file-down','PDF')}${S.fmt==='sheet'?row('file-down','CSV',{d:'This tab only'}):''}${S.fmt==='slides'?row('file-down','Pictures',{d:'One PNG for each slide'}):''}`,
 open:()=>`${row('external-link','With another app',{d:'Edits become new versions',on:1})}${row('folder','Open in folder')}<hr>${row('file-text','PDF copy with another app')}`,
 copy:()=>`${row('copy',S.fmt==='sheet'?'The selected cells':'The text',{on:1})}${row('link','File path')}`,
 more:()=>`${row('search','Find and replace',{k:'Ctrl F'})}<hr>${phone()?row('copy','Copy',{sub:1})+row('download','Download',{sub:1,a:'menu:download'})+row('external-link','Open',{sub:1,a:'menu:open'})+'<hr>':''}${row('history','Versions',{a:'state:history'})}${row('zoom-in','Zoom',{sub:1,k:''})}${row('shield-question-mark','Ask me first',{d:'CLIO’s changes go straight in. Turn on to approve each one before it does.',a:'noop'})}<hr>${row('git-fork','Where this came from')}${row('info',S.fmt==='doc'?'Document information':'File information')}${row('keyboard','Keyboard shortcuts',{k:'Ctrl /'})}`};
function toolbar(){
  const f=FMT[S.fmt],x=m=>S.menu===m;
  const split=(i,l,m)=>`<span class="split">${B(i,l,'noop')}${B('chevron-down',l+' options','menu:'+m,{c:'nar',x:x(m)})}</span>`;
  const nC=S.fmt==='doc'&&S.state!=='theirs'?(S.resolved?0:1):S.fmt==='slides'?0:0;
  const comments=`<button class="ib" data-act="${S.fmt==='doc'?'state:comment':'noop'}" aria-label="Comments${nC?', 1 open':''}" title="Comments">${ic('messages-square')}${nC?`<span class="n">${nC}</span>`:''}</button>`;
  return `<div class="tbar">${phone()?B('chevron-left','Back to the conversation','noop'):''}<div class="fn"><b title="${fileName()}">${fileName()}</b>${status()}</div><span class="sp"></span>
  ${phone()?'':B('at-sign','Add to message','noop')}${comments}${phone()?'':split('copy','Copy','copy')+split('download','Download','download')+split('external-link','Open','open')}${B('ellipsis','More actions','menu:more',{x:x('more')})}
  ${S.menu?`<div class="menu drop ${S.menu}" role="menu" aria-label="${S.menu}">${MENUS[S.menu]()}</div>`:''}</div>`;
}

/* ---------- the toolbox: one floating bar at the top, the same place in all three formats ---------- */
const HEAD=(i,l,k)=>row(i,l,{k,a:'tclose'});
const INSERT=()=>`${row('table','Table',{on:1,a:'ins:table'})}${row('image','Picture',{a:'ins:picture'})}${row('separator-horizontal','Page break',{a:'ins:break'})}<hr><div class="mt">Ask CLIO for</div>${row('chart-column','A chart',{d:'From a sheet or a CSV in this workspace',a:'askfor'})}${row('sigma','An equation',{a:'askfor'})}${row('asterisk','A footnote',{a:'askfor'})}`;
const STYLES=[['Title','pt','','title'],['Heading 1','p1','Ctrl Alt 1','h1'],['Heading 2','p2','Ctrl Alt 2','h2'],['Heading 3','p3','Ctrl Alt 3','h3'],['Body','pb','Ctrl Alt 0','body'],['Caption','pc','','cap']];
const styleRows=(act)=>STYLES.map(x=>`<button class="mr ${(S.fx.style||'Body')===x[0]?'on':''}" role="menuitemradio" aria-checked="${(S.fx.style||'Body')===x[0]}" data-act="${act}:${x[0]}"><span class="ml ${x[1]}">${x[0]}</span>${(S.fx.style||'Body')===x[0]?ic('check'):''}<kbd>${x[2]}</kbd></button>`).join('');
const TM={
 style:()=>styleRows('tset'),
 insert:()=>INSERT(),
 align:()=>row('text-align-start','Left',{k:'Ctrl L',a:'fx:align:left'})+row('text-align-center','Centre',{k:'Ctrl E',a:'fx:align:center'})+row('text-align-end','Right',{k:'Ctrl R',a:'fx:align:right'}),
 list:()=>row('list','Bulleted list',{k:'-',a:'blk:Bulleted list'})+row('list-ordered','Numbered list',{k:'1.',a:'blk:Numbered list'})+'<hr>'+row('indent-decrease','Move out',{k:'Shift Tab',a:'indent:-1'})+row('indent-increase','Move in',{k:'Tab',a:'indent:1'}),
 more:()=>S.fmt==='doc'?`${phone()?HEAD('text-align-start','Align')+row('redo-2','Redo',{k:'Ctrl Y',a:'redo'})+'<hr>':''}${phone()?'':row('indent-decrease','Move out',{k:'Shift Tab',a:'indent:-1'})+row('indent-increase','Move in',{k:'Tab',a:'indent:1'})}`
   :S.fmt==='slides'?`${phone()?HEAD('type','Text box')+HEAD('shapes','Shape')+HEAD('image','Picture'):''}${HEAD('chart-column','Chart')}${phone()?row('redo-2','Redo',{a:'redo'}):''}`
   :`${phone()?HEAD('arrow-down-up','Sort')+HEAD('funnel','Filter'):''}${HEAD('snowflake','Freeze first row')+HEAD('snowflake','Freeze first column')+'<hr>'+row('chart-column','Ask CLIO for a chart',{a:'askfor'})}${phone()?row('redo-2','Redo',{a:'redo'}):''}`,
 layout:()=>HEAD('panel-top','Title')+HEAD('columns-2','Two columns')+HEAD('layout-grid','Four boxes')+HEAD('square','Title only')+HEAD('file','Blank'),
 shape:()=>HEAD('square','Box')+HEAD('circle','Circle')+HEAD('arrow-right','Arrow')+HEAD('minus','Line'),
 num:()=>HEAD('','General <small>2.6014</small>')+HEAD('check','Number <small>2.60</small>')+HEAD('','Percent <small>260%</small>')+HEAD('','Scientific <small>2.60E+00</small>')+HEAD('','Date')+HEAD('','Text'),
 fn:()=>[['sigma','Sum','SUM'],['','Average','AVERAGE'],['','Count','COUNT'],['','Lowest','MIN'],['','Highest','MAX']].map(x=>row(x[0],x[1],{a:'fnc:'+x[2]})).join(''),
 sort:()=>HEAD('arrow-down-a-z','Lowest first')+HEAD('arrow-up-a-z','Highest first'),
 freeze:()=>HEAD('check','First row')+HEAD('','First column')+HEAD('','Up to this cell')};
const TMN={style:'Paragraph style',insert:'Insert',align:'Alignment',list:'Lists',more:'More tools',layout:'Layout',shape:'Shape',num:'Number format',fn:'Functions',sort:'Sort',freeze:'Freeze'};
const tm=(n,i,l,o={})=>o.t?T(o.t,'tm:'+n,{i,caret:1,x:S.tm===n,c:o.c}):B(i,l,'tm:'+n,{caret:o.caret!==0,x:S.tm===n});
const views=()=>{const doc=S.fmt==='doc',on=doc?S.view:S.state==='print'?'print':'grid',V=doc?[['text','Text','text-align-start'],['page','Page','file'],['print','Print','printer']]:[['grid','Grid','grid-3x3'],['print','Print','printer']];
  return `<span class="vs" role="group" aria-label="View">${V.map(x=>`<button data-act="view:${x[0]}" aria-pressed="${on===x[0]}" aria-label="${x[1]} view" title="${x[1]} view">${phone()?ic(x[2]):x[1]}</button>`).join('')}</span>`;};
function toolbox(){
  const f=S.fmt,ph=phone(),fu=full(),R_=S.state==='review';let h='';
  const ur=B('undo-2','Undo','undo',{k:'Ctrl Z'})+(ph?'':B('redo-2','Redo','redo',{k:'Ctrl Y'}));
  if(R_&&S.ab.review==='A'){const o=openCh();
    h=o.length?`${B('chevron-left','Previous change','prev')}<span class="cnt">Change ${o.indexOf(curCh())+1} of ${o.length}</span>${B('chevron-right','Next change','next')}<i></i>${T('Keep all','keepall')}${T('Revert all','revertall')}`:`<span class="cnt done">${ic('check')}All changes reviewed</span><i></i>${T('Done','state:rest')}`;
  }else if(f==='doc'){
    h=tm('style','','',{t:S.fx.style||'Body',c:'sty'})+'<i></i>'
     +(ph?tm('list','list','Lists'):B('list','Bulleted list','blk:Bulleted list')+B('list-ordered','Numbered list','blk:Numbered list')+(fu?B('indent-decrease','Move out','indent:-1')+B('indent-increase','Move in','indent:1'):'')+tm('align','text-align-start','Alignment'))
     +'<i></i>'+(ph?tm('insert','plus','Insert',{caret:0}):tm('insert','','',{t:'Insert'}))+'<i></i>'+ur+(fu?'':tm('more','ellipsis','More tools',{caret:0}))+'<i></i>'+views();
  }else if(f==='slides'){
    h=tm('layout',ph?'layout-template':'','Layout',ph?{}:{t:'Layout'})+B('square-plus','New slide','noop')+'<i></i>'
     +(ph?'':B('type','Text box','noop')+tm('shape','shapes','Shape')+B('image','Picture','noop')+B('chart-column','Chart','noop'))+(ph?tm('more','ellipsis','More tools',{caret:0}):'')
     +'<i></i>'+ur+'<i></i>'+B('captions','Speaker notes','notes',{p:S.state==='notes'||S.notes})+`<button class="present" data-act="state:present" aria-label="Present" title="Present">${ic('play')}</button>`;
  }else{
    h=tm('num','','',{t:'0.00',c:'num'})+(ph?'':B('decimals-arrow-left','Fewer decimals','noop')+B('decimals-arrow-right','More decimals','noop'))+'<i></i>'+tm('fn','sigma','Functions')
     +(ph?'':tm('sort','arrow-down-up','Sort')+B('funnel','Filter','noop'))+(fu?tm('freeze','','',{t:'Freeze'})+'<i></i>'+T('Ask for a chart','askfor'):tm('more','ellipsis','More tools',{caret:0}))+'<i></i>'+ur+'<i></i>'+views();
  }
  const back=(hasSel()||['shape','range','chart'].includes(S.state))&&!S.tm;
  return `<div class="toolwrap ${S.fold?'fold':''}"><div class="toolbox ${back?'back':''}" role="toolbar" aria-label="Tools">${h}</div><button class="tab" data-act="unfold" aria-label="Show the tools">${ic('chevron-down')}Tools</button>${S.tm?`<div class="menu tmenu" id="tmenu" role="menu" aria-label="${TMN[S.tm]}">${TM[S.tm]()}</div>`:''}</div>`;
}
/* ---------- the bar on a selection: the same core for text, a shape and cells ---------- */
const COLS=[['Automatic',''],['Grey','5'],['Teal','1'],['Blue','4'],['Green','6'],['Amber','2'],['Red','3'],['Plum','7']];
const FONTS=[['Calibri','Carlito,Calibri,sans-serif'],['Arial','Arial,Helvetica,sans-serif'],['Cambria','Caladea,Cambria,Georgia,serif'],['Times New Roman','"Times New Roman",Tinos,"Liberation Serif",serif'],['Courier New','"Courier New","Liberation Mono",monospace']];
const SM={
 style:()=>styleRows('fx:style')+'<hr>'+row('list','Bulleted list',{k:'-',a:'fx:style:Bulleted list'})+row('list-ordered','Numbered list',{k:'1.',a:'fx:style:Numbered list'})+row('text-quote','Quote',{a:'fx:style:Quote'}),
 font:()=>FONTS.map((x,i)=>`<button class="mr ${(S.fx.font||'Calibri')===x[0]?'on':''}" role="menuitemradio" aria-checked="${(S.fx.font||'Calibri')===x[0]}" data-act="fx:font:${x[0]}"><span class="ml" style='font-family:${x[1]}'>${x[0]}${i?'':'<small>This document’s font</small>'}</span>${(S.fx.font||'Calibri')===x[0]?ic('check'):''}</button>`).join('')+(S.fmt==='slides'?'':'<hr><p class="mn">'+(S.fmt==='doc'?'Text view':'Grid view')+' shows the document’s own font as CLIO’s. A font you pick for some words shows as itself.</p>'),
 size:()=>'<div class="szs">'+[8,9,10,11,12,14,16,18,24,32].map(x=>`<button class="mr ${(S.fx.size||baseSize())==x?'on':''}" role="menuitemradio" aria-checked="${(S.fx.size||baseSize())==x}" data-act="fx:size:${x}">${x}</button>`).join('')+'</div>',
 color:()=>`<div class="mt">Text colour</div>${COLS.map(x=>`<button class="mr ${(S.fx.color||'')===x[1]?'on':''}" role="menuitemradio" aria-checked="${(S.fx.color||'')===x[1]}" data-act="fx:color:${x[1]}"><b class="Aa" style="color:${x[1]?`var(--category-${x[1]})`:'inherit'}">A</b><span class="ml">${x[0]}</span>${(S.fx.color||'')===x[1]?ic('check'):''}</button>`).join('')}`,
 hl:()=>`<div class="mt">${S.fmt==='sheet'?'Cell colour':S.fmt==='slides'?'Fill colour':'Highlight'}</div>${[['None',''],...COLS.slice(2)].map(x=>`<button class="mr ${(S.fx.hl||'')===x[1]?'on':''}" role="menuitemradio" aria-checked="${(S.fx.hl||'')===x[1]}" data-act="fx:hl:${x[1]}"><b class="sw2" style="background:${x[1]?`color-mix(in oklab,var(--category-${x[1]}) 38%,transparent)`:'none'}"></b><span class="ml">${x[0]}</span>${(S.fx.hl||'')===x[1]?ic('check'):''}</button>`).join('')}`,
 more:()=>(phone()?`<div class="fr">${T(S.fx.font||'Calibri','sm:font',{caret:1,c:'fld'})}${T(S.fx.size||baseSize(),'sm:size',{caret:1,c:'fld n'})}</div>${row('strikethrough','Strikethrough',{a:'tog:strike'})}${S.fmt==='doc'?row('highlighter','Highlight',{a:'sm:hl',sub:1})+row('link','Link',{a:'fx:link:1'}):(S.fmt==='sheet'?row('paint-bucket','Cell colour',{a:'sm:hl',sub:1}):row('text-align-center','Align the whole box',{a:'sm:align',sub:1}))}<hr>`:'')
   +(S.fmt==='doc'?row('text-align-start','Align left',{k:'Ctrl L',a:'fx:align:left'})+row('text-align-center','Centre',{k:'Ctrl E',a:'fx:align:center'})+row('text-align-end','Align right',{k:'Ctrl R',a:'fx:align:right'})+'<hr>':S.fmt==='slides'?row('link','Link')+'<hr>':row('chart-column','Ask CLIO for a chart',{a:'askfor'})+'<hr>')
   +row('remove-formatting','Clear formatting',{k:'Ctrl \\',a:'fx:clear'})};
SM.align=()=>row('text-align-start','Left',{a:'fx:align:left'})+row('text-align-center','Centre',{a:'fx:align:center'})+row('text-align-end','Right',{a:'fx:align:right'});
const SMN={align:'Alignment',style:'Turn into',font:'Font',size:'Font size',color:'Text colour',hl:'Highlight',more:'More formatting'};
const baseSize=()=>S.fmt==='slides'?28:11;
function selBar(){
  const f=S.fmt,ph=phone(),fu=full(),sb=(n,t,c='')=>T(t,'sm:'+n,{caret:1,x:S.sm===n,c}),P=(k,i,l,key)=>B(i,l,'tog:'+k,{k:key,p:!!S.fx[k]});
  const col=S.fx.color?`var(--category-${S.fx.color})`:'currentColor',hl=S.fx.hl?`var(--category-${S.fx.hl})`:f==='slides'?'#1c3a5e':'var(--input)';
  const cBtn=B('','Text colour','sm:color',{t:`<span class="Aa">A<u style="background:${col}"></u></span>`,x:S.sm==='color',caret:!ph}),
   hBtn=B('',f==='sheet'?'Cell colour':f==='slides'?'Fill colour':'Highlight','sm:hl',{t:`<span class="Aa">${ic(f==='doc'?'highlighter':'paint-bucket')}<u style="background:${hl}"></u></span>`,x:S.sm==='hl',caret:!ph});
  const W_=f==='slides'&&hasSel(),box=f==='slides'&&W_;
  const al=ph?'':B({left:'text-align-start',center:'text-align-center',right:'text-align-end'}[S.fx.align||(f==='sheet'?'right':'left')],'Alignment','sm:align',{caret:1,x:S.sm==='align'});
  const lead=f==='doc'?sb('style',S.fx.style||'Body','sty')+'<i></i>':f==='sheet'?T('0.00','tm:num',{caret:1,c:'num'})+'<i></i>':'';
  const face=ph?'':sb('font',S.fx.font||'Calibri','fnt')+sb('size',S.fx.size||baseSize(),'siz');
  const biu=P('bold','bold','Bold','Ctrl B')+P('italic','italic','Italic','Ctrl I')+(f==='slides'&&!W_?'':P('under','underline','Underline','Ctrl U'))+(ph||f==='slides'?'':P('strike','strikethrough','Strikethrough','Ctrl Shift X'));
  const core=box?biu+`<span class="whole"><em>Whole box</em>${face}${cBtn}${al}</span>`
    :(face?face+'<i></i>':'')+biu+'<i></i>'+cBtn+(f==='slides'||ph?'':hBtn)+(f==='doc'?'':al);
  const own=f==='doc'&&!ph?B('link','Link','fx:link:1',{k:'Ctrl K',p:!!S.fx.link})+(fu?B('remove-formatting','Clear formatting','fx:clear'):''):f==='slides'&&!ph&&!box?B('link','Link','noop',{k:'Ctrl K'}):'';
  const head=box&&S.sm&&!['more'].includes(S.sm)?'<div class="mt">For the whole box</div>':'';
  return `<div class="fbar" id="fbar" role="toolbar" aria-label="${f==='doc'?'Format the selected text':box?'Format the selected words, or their box':f==='slides'?'Format the whole box':'Format the selected cells'}">${lead}${core}${own}<i></i>${B('message-square-plus','Comment',f==='doc'?'state:comment':'noop')}${ph?B('at-sign','Ask CLIO','ask'):T('Ask CLIO','ask')}${B('ellipsis','More formatting','sm:more',{x:S.sm==='more'})}</div>${S.sm?`<div class="menu smenu" id="smenu" role="menu" aria-label="${SMN[S.sm]}">${head}${SM[S.sm]()}</div>`:''}`;
}
const fxCss=()=>{const x=S.fx,ft=x.font&&FONTS.find(y=>y[0]===x.font);return [x.bold&&'font-weight:700',x.italic&&'font-style:italic',(x.under||x.strike)&&`text-decoration:${x.under?'underline':''} ${x.strike?'line-through':''}`,x.color&&`color:${tint(x.color)}`,ft&&x.font!=='Calibri'&&`font-family:${ft[1].replace(/"/g,"'")}`,x.size&&x.size!=baseSize()&&`font-size:${(x.size/baseSize()).toFixed(2)}em`,x.align&&`text-align:${x.align}`].filter(Boolean).join(';')};
const tint=c=>`color-mix(in oklab,var(--category-${c}) 68%,var(--foreground))`;
/* beside the conversation, Ask CLIO puts what you chose into the message box; without it, a box opens here */
const askBox=()=>S.ask&&S.w!=='docked'?`<div class="askbar">${ic('at-sign')}<span class="askin" contenteditable="true" role="textbox" aria-label="Ask CLIO" data-ph="Ask CLIO to change this ${S.fmt==='doc'?'document':S.fmt==='slides'?'deck':'sheet'}"></span>${B('x','Close','ask')}<button class="send" aria-label="Send" data-act="ask">${ic('arrow-up')}</button></div>`:'';

/* ---------- Word document ---------- */
const TXT={1:['2.6','2.60 ± 0.24'],2:['','Leaving out November 2026, an unusually large step up from October, changes the 2020s slope only from 2.615 to 2.608 ppm per year. The last point does not carry the result.'],3:['with 95% confidence intervals','with 95% confidence intervals from a fit to the annual means']};
const WHO={1:['Summary','Added the uncertainty','Put the uncertainty beside the 2020s number'],2:['Method','Added two sentences','say what happens without November 2026'],3:['Figure 1 caption','Said where the intervals come from','Put the uncertainty beside the 2020s number']};
const curCh=()=>{const o=openCh();return o.includes(S.cur)?S.cur:(o[0]||0)};
function chg(i){
  const [a,b]=TXT[i],r=S.ch[i];
  if(S.state==='review'){ if(r==='kept')return b; if(r==='rev')return a;
    return `<span class="chg ${curCh()===i?'cur':''}" id="c${i}" data-act="cur:${i}" role="button" tabindex="0" aria-label="Change by CLIO in ${WHO[i][0]}">${a?`<del>${a}</del> `:''}<ins>${b}</ins></span>`;}
  if(S.state==='history'){ if(S.ver===5) return b; if(S.ver===4) return `<span class="chg">${a?`<del>${a}</del> `:''}<ins>${b}</ins></span>`; return a;}
  if(S.state==='live'&&i===2) return `<span id="live"></span>`;
  if(S.state==='knows'&&i===1) return `<span class="chg" id="c1"><ins>${b}</ins></span>`;
  return S.state==='comment'||S.state==='menus'?b:a;
}
function bars(w=230,h=150,d0){
  const d=d0||[['1960s',.81,.10],['1970s',1.24,.11],['1980s',1.61,.08],['1990s',1.58,.2],['2000s',2.04,.06],['2010s',2.43,.1],['2020s',2.60,.24]],y=v=>h-v/3.1*h,bw=w/7;
  return `<g class="grid">${[0,.5,1,1.5,2,2.5,3].map(v=>`<path d="M0 ${y(v)}H${w}"/><text x="-5" y="${y(v)+3}" text-anchor="end">${v.toFixed(1)}</text>`).join('')}</g>`+d.map((r,i)=>{const x=i*bw+bw*.14,c=i*bw+bw/2;return `<rect x="${x}" y="${y(r[1])}" width="${bw*.72}" height="${h-y(r[1])}" class="bar ${i===6?'part':''}"/><path class="er" d="M${c} ${y(r[1]+r[2])}V${y(r[1]-r[2])}M${c-3} ${y(r[1]+r[2])}h6M${c-3} ${y(r[1]-r[2])}h6"/><text x="${c}" y="${y(r[1]+r[2])-4}" text-anchor="middle">${r[1].toFixed(2)}</text><text x="${c}" y="${h+12}" text-anchor="middle">${r[0]}</text>`}).join('');
}
const figure=()=>`<svg class="fig" viewBox="0 0 516 196" role="img" aria-label="Figure 1: monthly carbon dioxide at Mauna Loa, and growth rate by decade"><g transform="translate(30 22)"><text class="h" x="0" y="-8">(a) Monthly CO₂, Mauna Loa (ppm)</text><g class="grid">${[320,340,360,380,400,420].map(v=>{const y=136-(v-305)/132*136;return `<path d="M0 ${y}H200"/><text x="-4" y="${y+3}" text-anchor="end">${v}</text>`}).join('')}${[1960,1980,2000,2020].map(v=>`<text x="${(v-1956)/73*200}" y="149" text-anchor="middle">${v}</text>`).join('')}</g><path d="${DATA.mm}" class="l1"/><path d="${DATA.ds}" class="l2"/></g><g transform="translate(276 22)"><text class="h" x="0" y="-8">(b) Rate by decade (ppm/yr, ±95% CI)</text>${bars(232,136)}</g></svg>`;
const TAB=[['1960s',120,320.3,.81,'±0.10','–'],['1970s',120,330.9,1.24,'±0.11','+0.43'],['1980s',120,345.7,1.61,'±0.08','+0.37'],['1990s',120,360.6,1.58,'±0.20','−0.03'],['2000s',120,378.8,2.04,'±0.06','+0.46'],['2010s',120,400.4,2.43,'±0.10','+0.39'],['2020s*',83,421.5,2.60,'±0.24','+0.17']];
const SAY={old:'The one pause is the 1990s (1.58 ppm/yr), which is statistically indistinguishable from the 1980s (1.61 ppm/yr).',you:'The 1990s did not rise, but the step down from the 1980s is smaller than the uncertainty.',clio:'The 1990s rate (1.58 ± 0.20 ppm/yr) cannot be told apart from that of the 1980s (1.61 ± 0.08 ppm/yr).'};
function part1(){
  const s=S.state,com=s==='comment'&&!S.resolved,kn=s==='knows';
  const H=s==='history'&&S.ver===3,seas='Using the deseasonalized values removes the annual cycle of about ±6 ppm that would otherwise add scatter.';
  return `<h1>How fast has ${CO2} at Mauna Loa risen since 1960?</h1>
  <h2>Summary</h2><p id="sum">The rate of atmospheric ${CO2} increase at Mauna Loa has risen in every decade since 1960, from 0.81 ppm per year in the 1960s to about ${chg(1)} ppm per year in the 2020s, a factor of roughly 3.2. <span id="sen" class="${com?'comd':s==='both'?'alted':''}">${s==='both'?SAY.you:SAY.old}</span> Growth in the 2000s and 2010s was ${kn?'':'clearly '}faster than in the decades before. The 2020s estimate is provisional because the decade is incomplete and its uncertainty is the widest of the seven; it is not yet distinguishable from the 2010s.<span id="mine"></span></p>${s==='insert'?'<p id="slash">/</p>':''}
  <h2>Method</h2><p id="met">The data are the NOAA GML and Scripps monthly means for Mauna Loa (co2_mm_mlo.csv), March 1958 to November 2026. For each calendar decade I took the monthly deseasonalized ${CO2} series ${kn?'':'(column “deseasonalized”, ppm) '}and fitted an ordinary least-squares line against decimal date; the slope is the decade’s growth rate in ppm per year. ${H?`<span class="chg mine"><ins>${seas}</ins></span>`:seas} Uncertainty is the 95% confidence interval from a separate fit to the ten annual means of each decade, which avoids treating autocorrelated monthly values as independent. ${chg(2)}</p>
  <div class="figw own" contenteditable="false">${figure()}</div><p class="capt"><b>Figure 1.</b> (a) Monthly mean and deseasonalized ${CO2} at Mauna Loa, 1958–2026. (b) Growth rate in each decade from a least-squares fit to deseasonalized monthly values, ${chg(3)}. The 2020s bar (lighter) covers January 2020 to November 2026 only.</p>`;
}
const part2=()=>`<h2>Decadal growth rates</h2><div class="tblo"><div class="tblw"><table class="dt"><thead><tr><th>Decade</th><th>Months in fit</th><th>Mean ${CO2} (ppm)</th><th>Growth rate (ppm/yr)</th><th>95% CI</th><th>Change vs. previous</th></tr></thead><tbody>${TAB.map(r=>`<tr>${r.map((c,i)=>`<td>${i===3?c.toFixed(2):c}</td>`).join('')}</tr>`).join('')}</tbody></table></div></div><p class="capt"><b>Table 1.</b> Growth rate of deseasonalized monthly ${CO2} at Mauna Loa by decade. *2020s is incomplete (January 2020 to November 2026).</p>
  <h2>Caveats</h2><ul><li><b>Provisional 2020s.</b> The decade is 83 of 120 months, and the last point is 1.2 ppm above October, so it is worth rechecking against the next NOAA release.</li><li><b>Site change.</b> December 2022 to early July 2023 values come from Maunakea, about 21 miles north, after the eruption.</li><li><b>Data provenance.</b> Values through April 1974 are from the Scripps record and carry no daily counts.</li><li><b>Scope.</b> One site, with no comparison to emissions or other stations${S.state==='knows'?', and no claim about causes':''}.</li></ul>`;
const theirs=()=>`<h1>Notes on the 2022 site change</h1><p>The Mauna Loa eruption stopped the measurements there on 29 November 2022. From December 2022 to 4 July 2023 the values come from the Maunakea Observatories, about 21 miles north.</p><h2>What to watch for</h2><ul><li>The data file has no missing months, so the change is not visible in the numbers.</li><li>The header of the file says which months are affected.</li><li>Seven monthly values are affected, all in the 2020s.</li></ul><h2>For the next meeting</h2><p>Decide whether the 2020s rate should be shown with and without those months.</p>`;
const insertMenu=()=>{const q=slashText().slice(1).trim().toLowerCase(),f=h=>q?h.split(/(?=<button)|(?=<hr>)|(?=<div)/).filter(x=>x.startsWith('<button')&&x.replace(/<[^>]+>/g,'').toLowerCase().includes(q)).join('')||'<p class="mn">Nothing by that name</p>':h;
  return `<div class="menu ins" id="ins" role="menu" aria-label="Insert">${f(`<div class="mt">Insert here</div>${INSERT()}<hr><div class="mt">Turn this line into</div>${row('heading-1','Heading 1',{k:'#',a:'blk:Heading 1'})}${row('heading-2','Heading 2',{k:'##',a:'blk:Heading 2'})}${row('list','Bulleted list',{k:'-',a:'blk:Bulleted list'})}${row('list-ordered','Numbered list',{k:'1.',a:'blk:Numbered list'})}<hr>${row('at-sign','Ask CLIO to write here',{a:'askfor'})}`)}</div>`;};
const acts=(a,b,c=true)=>`<div class="acts">${T(a,'keep',{c:'pri'})}${T(b,'revert')}${c?B('message-square-plus','Comment on this change','cc',{x:!!S.cc}):''}</div>${S.cc?ccBox():''}`;
const ccBox=()=>`<div class="rep ccb"><span class="askin" contenteditable="true" role="textbox" aria-label="Comment on this change" data-ph="Tell CLIO what to do differently"></span><div class="rb"><span>CLIO sees the change you are commenting on</span><span class="sp"></span><button class="send" aria-label="Send comment" data-act="ccsend">${ic('arrow-up')}</button></div></div>`;
function liveCard(){
  const d=S.live===2;
  if(S.live===3||S.live===4) return `<div class="card tiny" id="lcard" role="status">${ic(S.live===3?'check':'undo-2')}${S.live===3?'Kept':'Put back as it was'}${B('undo-2','Undo','replay0')}</div>`;
  if(!d) return `<div class="card tiny" id="lcard">${AG()}<span id="lmsg">${S.fmt==='doc'?'Lands when you pause':S.fmt==='slides'?'You can keep working':'You can keep working'}</span>${STOP('Stop CLIO')}</div>`;
  return `<div class="card" id="lcard">${AG()}<div><b>CLIO</b> ${{doc:'added two sentences',slides:'added slide 5',sheet:'filled G3:G8 from =C3-C2'}[S.fmt]}<small>${({doc:'10:34 PM',slides:'10:38 PM',sheet:'10:56 PM'})[S.fmt]}, in the file now</small></div>${acts('Keep','Revert')}</div>`;
}
function reviewCard(){const i=curCh();if(!i)return'';const w=WHO[i];
  return `<div class="card rev" id="rcard">${AG()}<div><b>CLIO</b> ${w[1].toLowerCase()}<small>10:34 PM. You asked: “${w[2]}”</small></div>${acts('Keep','Revert')}</div>`;}
function reviewList(){const B_=S.ab.review==='B';if(!B_)return'';
  return `<aside class="side" aria-label="Changes"><header><b>Changes by CLIO</b><span class="sp"></span>${B('x','Close','state:rest')}</header><p class="why">You asked: “Put the uncertainty beside the 2020s number, and say what happens without November 2026.”</p>${[1,2,3].map(i=>{const r=S.ch[i],[a,b]=TXT[i];return `<div class="li ${curCh()===i?'cur':''} ${r?'done':''}" data-act="cur:${i}"><b>${WHO[i][0]}</b><p>${a?`<del>${a}</del> `:''}<ins>${b}</ins></p>${r?`<small>${ic(r==='kept'?'check':'undo-2')}${r==='kept'?'Kept':'Reverted'}</small>`:`<div class="acts">${T('Keep','keep:'+i,{c:'pri'})}${T('Revert','revert:'+i)}</div>`}</div>`}).join('')}<footer>${T('Keep all','keepall')}${T('Revert all','revertall')}</footer></aside>`;}
function thread(){
  return `<div class="thr" id="thr" role="dialog" aria-label="Comment thread">${S.resolved?'':`<header><span class="tag">Answered</span><span class="sp"></span>${B('check','Resolve','resolve')}${B('x','Close','state:rest')}</header>
  <div class="cm">${YOU()}<div><b>You</b><time>10:40 PM</time><p>Is the 1990s pause real, or just noise?</p></div></div>
  <div class="cm">${AG()}<div><b>CLIO</b><time>10:41 PM</time><p>The data cannot tell. The 1990s rate is 1.58 ± 0.20 and the 1980s is 1.61 ± 0.08, so the intervals overlap. “No clear rise” would be safer than “pause”.</p><button class="lnk" data-act="noop">Make that change</button></div></div>
  ${S.replies.map(r=>`<div class="cm">${YOU()}<div><b>You</b><time>now</time><p>${r}</p></div></div>`).join('')}
  <div class="rep"><span class="askin" contenteditable="true" role="textbox" aria-label="Reply" data-ph="Reply"></span><div class="rb"><label><input type="checkbox" checked> Send to CLIO</label><span class="sp"></span><button class="send" aria-label="Post reply" data-act="reply">${ic('arrow-up')}</button></div></div>`}</div>`;}
const VERS=[[5,'you','You','Kept 3 changes, edited the title','10:38 PM','Now'],[4,'ag','CLIO','Added the uncertainty and the November check','10:34 PM','Version 4'],[3,'you','You','Explained why the seasonal cycle is removed','10:33 PM','Version 3'],[2,'you','You','Edited in another app','10:32 PM','Version 2'],[1,'ag','CLIO','Wrote the report','10:30 PM','Version 1']];
const hist=()=>`<aside class="side" aria-label="Versions"><header><b>Versions</b><span class="sp"></span>${B('x','Close versions','state:rest')}</header><div class="seg2" role="group" aria-label="Show versions by">${[['all','All'],['you','You'],['ag','CLIO']].map(x=>`<button data-act="vf:${x[0]}" aria-pressed="${S.verFilter===x[0]}">${x[1]}</button>`).join('')}</div>${VERS.filter(v=>S.verFilter==='all'||v[1]===S.verFilter).map(v=>`<button class="ver ${S.ver===v[0]?'cur':''}" aria-current="${S.ver===v[0]}" data-act="ver:${v[0]}">${v[1]==='ag'?AG():YOU()}<span><b>${v[2]}</b><time>${v[4]}</time><span class="d">${v[3]}</span><small>${v[5]}</small></span></button>`).join('')}</aside>`;
function docView(){
  const s=S.state,side=s==='history'?hist():s==='review'?reviewList():'';
  const v=s==='history'&&VERS.find(x=>x[0]===S.ver);
  const lock=s==='history',ed=(k,h)=>`<div class="ed" data-e="${k}" ${lock?'':'contenteditable="true"'} role="textbox" aria-multiline="true" aria-label="Document text" spellcheck="false">${h}</div>`;
  const th=s==='theirs',pc=S.view==='print'?'paper':'clio',pg=(k,h,n)=>`<div class="doc page ${pc}" ${n===1?'id="doc"':''}>${th?'<div class="phd">Ridge Lab, working notes</div>':''}${ed(k,h)}${th?'<div class="pf">Draft 3, page 1</div>':''}</div>`;
  const body=S.view!=='text'?(th?pg('t1',theirs(),1):pg('p1',part1(),1)+pg('p2',part2(),2)):`<div class="doc flow" id="doc">${th?`<button class="only" data-act="view:page">This document also has a page header and footer. See them in Page view.</button>${ed('t1',theirs())}`:`${ed('p1',part1())}<button class="pbk" data-act="view:page" title="See the pages in Page view"><span>Page break</span></button>${ed('p2',part2())}`}</div>`;
  const icon=s==='comment'||(!S.resolved&&['rest','text','menus'].includes(s));
  return `${v?`<div class="banner">${v[1]==='ag'?AG():YOU()}<span><b>${v[5]==='Now'?'The document now':v[5]+', by '+v[2]}</b>${v[0]===5?'':v[0]>2&&v[0]<5?'. What it changed is marked.':'.'}</span><span class="sp"></span>${v[0]===5?'':T('Restore this version','noop')}</div>`:''}<div class="wbody"><div class="cwrap">${s==='history'||(s==='review'&&S.ab.review==='B')?'':toolbox()}<div class="canvas ${S.view==='text'?'flowc':'pr'} ${s==='history'||(s==='review'&&S.ab.review==='B')?'nt':''}">${body}<div class="layer" id="layer"><div id="slot"></div>${s==='live'?`<div class="mark" id="mark">${AG()}<span>CLIO</span></div>`+liveCard():''}${s==='review'&&S.ab.review==='A'?reviewCard():''}${s==='review'?openCh().map(i=>`<div class="mk" data-for="c${i}">${AG()}</div>`).join(''):''}${s==='knows'?`<div class="mk" data-for="c1">${AG()}</div>`:''}${s==='both'&&!S.alt?`<div class="card alt" id="alt" role="group" aria-label="CLIO’s version of this sentence">${AG()}<div><small>CLIO’s version, not in the file</small><p>${SAY.clio}</p></div><div class="acts">${T('Use CLIO’s','alt:use')}${T('Leave mine','alt:leave')}</div></div>`:''}${icon?`<button class="cicon" id="cicon" aria-label="Comment on “The one pause is the 1990s”, answered" title="Comment, answered by CLIO" data-act="state:comment">${ic('message-square')}</button>`:''}${s==='comment'?thread():''}</div></div>${askBox()}</div>${side}</div>`;
}

/* ---------- slides ---------- */
const yr=()=>{const w=560,h=250,n=DATA.rise.length;return `<svg x="0" viewBox="-34 -8 610 300" class="sfig"><g class="grid">${[0,1,2,3].map(v=>`<path d="M0 ${h-v/3.7*h}H${w}"/><text x="-8" y="${h-v/3.7*h+5}" text-anchor="end">${v}</text>`).join('')}${[1960,1970,1980,1990,2000,2010,2020].map(y=>`<text x="${(y-1960+.5)*w/n}" y="${h+22}" text-anchor="middle">${y}</text>`).join('')}</g>${DATA.rise.map((v,i)=>`<rect x="${i*w/n+1}" width="${w/n-2}" y="${h-v/3.7*h}" height="${v/3.7*h}" fill="${v>3.5?'#e0562b':'#158a8a'}"/>`).join('')}</svg>`};
const src=()=>'';
const SITES=[['1958 to April 1974','Scripps record at Mauna Loa','No daily counts or spread'],['May 1974 to November 2022','NOAA at Mauna Loa','The longest stretch, one site'],['December 2022 to July 2023','Maunakea, about 21 miles north','The eruption had stopped measurements'],['Since July 2023','NOAA at Mauna Loa again','Ends November 2026 in this file']];
function slideHTML(k,n,step=9){
  if(k==='title') return `<div class="slide navy" data-k="${k}"><h1>Sixty-eight years of carbon dioxide on a Hawaiian mountain</h1><div class="k3"><div><b>316 ppm</b>annual mean, 1959</div><div id="shp"><b>427 ppm</b><span id="wrd">annual mean, 2025</span></div><div class="o"><b>+111 ppm</b>a rise of 35% in 66 years</div></div></div>`;
  if(k==='rec') return `<div class="slide" data-k="${k}"><h2>The record: a steady climb with a yearly breathing cycle on top</h2><div class="two"><div><h4>${CO2} concentration (ppm), monthly, 1958–2026</h4><svg viewBox="-34 -8 424 298" class="sfig"><g class="grid">${[300,320,340,360,380,400,420,440].map(v=>{const y=262-(v-300)/140*262;return `<path d="M0 ${y}H380"/><text x="-6" y="${y+4}" text-anchor="end">${v}</text>`}).join('')}${[1960,1980,2000,2020].map(v=>`<text x="${(v-1955)/74*380}" y="281" text-anchor="middle">${v}</text>`).join('')}</g><path d="${DATA.mmS}" fill="none" stroke="#9fb7bd" stroke-width="1.2"/><path d="${DATA.dsS}" fill="none" stroke="#e0562b" stroke-width="1.4"/></svg></div><div class="ms"><h4>Milestones (seasonal cycle removed)</h4><p>Passed 350 ppm <b>Nov 1987</b></p><p>Passed 400 ppm <b>Mar 2015</b></p><p>Passed 420 ppm <b>Apr 2023</b></p><em><b>The wiggle is the Northern Hemisphere’s plants:</b> ${CO2} peaks in May and bottoms out in September–October. The climb beneath it does not reverse.</em></div></div>${src(n)}</div>`;
  if(k==='rise') return `<div class="slide" data-k="${k}"><h2>How fast it rises: each year adds more than it used to</h2><div class="two"><div><h4>Rise in annual-mean ${CO2} over the previous year (ppm per year)</h4>${yr()}</div><div class="ms"><h4>Average rise, ppm per year</h4><table>${[['1960s','0.86'],['1970s','1.22'],['1980s','1.64'],['1990s','1.53'],['2000s','1.91'],['2010s','2.40'],['2020–25','2.62']].map(r=>`<tr><td>${r[0]}</td><td>${r[1]}</td></tr>`).join('')}</table><em>About three times faster than in the 1960s. 2024 was the largest rise in the record.</em></div></div>${src(n)}</div>`;
  if(k==='stop') return `<div class="slide" data-k="${k}"><h2>The same story as a stopwatch: each 10 ppm arrives sooner</h2><div class="k3 lt"><div><b>9 years</b>from 320 to 330 ppm (1965–1974)</div><div class="o"><b>3.6 years</b>from 420 to 430 ppm (2023–2026)</div></div><p class="bd">A constant rise would give equal steps. Shorter steps mean the rise itself is speeding up.</p>${src(n)}</div>`;
  if(k==='where') return `<div class="slide" data-k="${k}"><h2>${step>0?'Where the numbers were measured':'<span class="ghost">Title</span>'}</h2><div class="sites">${SITES.map((r,i)=>i<step-0?`<div class="${i===2?'o':''}"><b>${r[0]}</b><span>${r[1]}</span><small>${r[2]}</small></div>`:`<div class="gh"></div>`).join('')}</div>${step>3?'<p class="bd">Seven months come from another summit. The header of the data file says which ones.</p>':''}${src(n)}</div>`;
  return `<div class="slide" data-k="${k}"><h2>What this record leaves out</h2><div class="g4"><div><b>One place, not the planet</b>It tracks well-mixed background air, but cannot show regional differences.</div><div><b>Concentration, not causes</b>No emissions, no sources and no temperature; those need other data.</div><div><b>Patched and pieced together</b>Two months are interpolated, and seven came from Maunakea.</div><div><b>Averages hide detail</b>Monthly means smooth over daily swings, and 2026 stops in November.</div></div>${src(n)}</div>`;
}
/* a slide as it is now: what was typed into it, or the sample */
function sl(k,n,step=9){const h=slideHTML(k,n,step),e=ED.slides&&ED.slides[k];if(!e||(k==='where'&&step<9))return h;const t=document.createElement('div');t.innerHTML=h;t.firstElementChild.innerHTML=e;return t.innerHTML;}
const noIds=h=>h.replace(/ id="\w+"/g,'').replace(/ contenteditable="\w+"/g,'');
const deck=()=>S.state==='live'&&S.live!==4?['title','rec','rise','stop','where','out']:['title','rec','rise','stop','out'];
const NOTES={title:'About 1 minute. The data are the NOAA and Scripps monthly means; ppm is parts per million of dry air. Ask the room: how would you know CO₂ in the air is changing? Keeling started measuring at Mauna Loa in 1958 (Scripps; NOAA took over the record later). The three numbers are annual means computed from this file: 1959 = 316.0 ppm, 2025 = 427.3 ppm. 1958 and 2026 are partial years, so I use the complete calendar years.',rec:'About 2.5 minutes. Grey is the monthly mean; orange is the same with the average seasonal cycle removed. Point out the lowest month, October 1958 at 312.4 ppm.',rise:'About 2.5 minutes. Each bar is one year’s mean minus the year before. Year-to-year ups and downs are large, so do not over-read any one year.',stop:'About 2 minutes. This is slide 3 in a way students can picture.',where:'About 1 minute. Ask whether moving 21 miles could matter, then show that the curve does not jump.',out:'About 2 minutes, then questions. What other measurements would you need to say where the CO₂ comes from?'};
function slidesView(){
  const s=S.state,d=deck();
  if(s==='live'&&S.live===0&&S.slide<4) S.slide=4;
  const k=d[Math.min(S.slide,d.length-1)],n=Math.min(S.slide,d.length-1)+1;
  const left=(full()||S.ab.strip==='B')&&!phone();
  const stp=s==='live'&&S.live<2?(S.stp??0):9;
  const strip=`<div class="strip2 ${left?'left':''}" role="listbox" aria-label="Slides">${d.map((x,i)=>`<button class="th ${i===n-1?'cur':''} " role="option" aria-selected="${i===n-1}" aria-label="Slide ${i+1}" data-act="slide:${i}"><span class="no">${i+1}</span><span class="tw"><span class="ts">${noIds(sl(x,i+1,x==='where'?stp:9))}</span></span>${x==='where'&&s==='live'&&S.live<3?`<span class="tl">${AG()}${S.live<2?'Adding':'New'}</span>`:''}</button>`).join('')}<button class="th add" aria-label="New slide" title="New slide" data-act="noop">${ic('plus')}</button></div>`;
  const notes=s==='notes'||S.notes?`<div class="notes open"><div class="nh"><b>Notes, slide ${n}</b><span class="sp"></span><small>About ${k==='title'||k==='where'?1:2} minute${k==='title'||k==='where'?'':'s'}</small>${B('chevron-down','Close notes','notes')}</div><div class="nt" contenteditable="true" role="textbox" aria-label="Speaker notes">${NOTES[k]}${s==='notes'?'<span class="caret me"></span>':''}</div></div>`:`<button class="notes" data-act="notes" aria-expanded="false"><b>Notes</b><span>${NOTES[k]}</span>${ic('chevron-right','car')}</button>`;
  return `<div class="wbody sl ${left?'hasleft':''}">${left?strip:''}<div class="scol">${toolbox()}<div class="stage" id="stage"><div class="sbox " id="sbox">${sl(k,n,k==='where'?stp:9).replace('<div class="slide','<div contenteditable="true" spellcheck="false" role="textbox" aria-multiline="true" aria-label="Slide text" data-e="'+k+'" class="slide')}</div><div class="layer" id="layer"><div id="slot"></div>${s==='live'&&k==='where'?liveCard():''}</div></div>${askBox()}${notes}${left?'':strip}</div></div>`;
}
const present=()=>`<div class="pres" role="dialog" aria-label="Presenting"><div class="pbox" id="pbox">${noIds(sl(deck()[S.slide],S.slide+1))}</div><div class="pctl">${B('chevron-left','Previous slide','pp')}<span>${S.slide+1} of ${deck().length}</span>${B('chevron-right','Next slide','pn')}<i></i>${B('captions','Show my notes on this screen','pnotes',{p:!!S.pn})}${B('x','Leave the presentation','state:rest',{k:'Esc'})}</div>${S.pn?`<div class="pn">${NOTES[deck()[S.slide]]}</div>`:''}</div>`;

/* ---------- sheet ---------- */
const COL=['A','B','C','D','E','F','G','H'];
const HEADS=['Decade','Months used','Rate, ppm/yr','± 95% CI','First annual mean','Last annual mean'];
const R=[['1960s',120,.81,.10,316.91,324.62],['1970s',120,1.24,.11,325.68,336.83],['1980s',120,1.61,.08,338.76,353.20],['1990s',120,1.58,.20,354.45,368.54],['2000s',120,2.04,.06,369.71,387.64],['2010s',120,2.43,.10,390.10,411.65],['2020s',83,2.60,.24,414.21,429.24]];
const Gv=['','+0.43','+0.37','−0.03','+0.46','+0.39','+0.17'];
function formula(c){const k=c[0],r=+c.slice(1),i=r-2;if(r===1)return HEADS[COL.indexOf(k)]||(k==='G'&&gOn()?'Change from decade before':'');if(!R[i])return'';const a=4+i*10,b=i===6?70:a+9;
  return {A:R[i][0],B:`=COUNTIFS(data!A:A,">=${1960+i*10}",data!A:A,"<${1970+i*10}")`,C:`=SLOPE(annual!B${a}:B${b}, annual!A${a}:A${b})`,D:`=T.INV.2T(0.05, ${i===6?5:8})*annual!F${a}`,E:`=annual!B${a}`,F:`=annual!B${b}`,G:gOn()&&i?`=C${r}-C${r-1}`:''}[k]||'';}
const gOn=()=>S.state==='live'&&S.live!==4;
/* what a cell holds, what it shows, and a small calculator for the formulas people try first */
const raw=k=>S.cells[k]!==undefined?S.cells[k]:formula(k);
function sample(k){const c=COL.indexOf(k[0]),i=+k.slice(1)-2;if(i===-1)return HEADS[c]||'';if(R[i]&&c<6)return R[i][c];if(k==='A10')return '2020s: January 2020 to November 2026 only.';return '';}
function val(k,d=0){if(d>20)return NaN;const x=S.cells[k];if(x===undefined)return sample(k);if(x[0]!=='=')return x!==''&&!isNaN(x)?+x:x;return calc(x.slice(1),d+1);}
function calc(s,d){const list=t=>t.split(',').flatMap(p=>{const m=p.trim().match(/^([A-H])(\d+):([A-H])(\d+)$/i);if(!m)return [calc(p,d)];const o=[];for(let c=COL.indexOf(m[1].toUpperCase());c<=COL.indexOf(m[3].toUpperCase());c++)for(let r=+m[2];r<=+m[4];r++)o.push(val(COL[c]+r,d));return o;}).filter(x=>typeof x==='number'&&!isNaN(x));
  const F={SUM:l=>l.reduce((x,y)=>x+y,0),AVERAGE:l=>l.reduce((x,y)=>x+y,0)/l.length,COUNT:l=>l.length,MIN:l=>Math.min(...l),MAX:l=>Math.max(...l)};
  let p;do{p=s;s=s.replace(/([A-Z]+)\(([^()]*)\)/i,(m,f,t)=>F[f.toUpperCase()]?'('+F[f.toUpperCase()](list(t))+')':'?')}while(p!==s);
  s=s.replace(/\b([A-H])(\d{1,2})\b/gi,(m,c,r)=>{const v=val(c.toUpperCase()+r,d);return typeof v==='number'?'('+v+')':v===''?'0':'?'});
  if(!/^[\d.+\-*\/() e]+$/i.test(s))return '#NAME?';try{const v=Function('return '+s)();return isFinite(v)?v:'#DIV/0!'}catch{return '#NAME?'}}
const show=k=>{const v=val(k),c=COL.indexOf(k[0]);return typeof v==='number'?(Number.isInteger(v)&&(c===1||S.cells[k]!==undefined)?String(v):v.toFixed(2)):String(v).replace(/</g,'&lt;')};
const range_=()=>[2,3,4,5,6,7,8].map(r=>val('C'+r)).filter(x=>typeof x==='number');
function sheetView(){
  const s=S.state;if(s==='print')return toolboxed(`<div class="canvas pr"><div class="doc page paper land" id="doc"><table class="dt"><thead><tr>${HEADS.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${R.map((r,j)=>`<tr>${r.map((c,i)=>`<td>${show(COL[i]+(j+2))}</td>`).join('')}</tr>`).join('')}</tbody></table><p class="by">2020s: January 2020 to November 2026 only.</p></div></div>`)+sheetTabs('');
  const live=s==='live',n=live?(S.live>=2?7:(S.stp??0)):0;
  const rng=s==='range',ch=s==='chart',cell=rng||ch?'C2':live?'G'+Math.min(8,2+n):S.cell;
  const inR=(c,r)=>rng?c===2&&r>=2&&r<=8:false, src_=(c,r)=>ch&&c<=3&&r>=2&&r<=8;
  const rows=full()?30:phone()?16:26,cols=phone()?7:full()?8:7;
  let h=`<table class="grid2" id="grid" style="width:${34+(full()?[120,160,160,160,160,160,210,240]:[74,88,92,82,92,92,122]).reduce((x,y)=>x+y)}px"><colgroup><col class="rn">${COL.slice(0,cols).map(c=>`<col class="c${c}">`).join('')}</colgroup><thead><tr><th></th>${COL.slice(0,cols).map((c,i)=>`<th class="${(cell[0]===c&&!live&&!ch)||inR(i,2)?'hot':''} ${c==='G'&&gOn()&&S.live<3?'agc':''}" id="h${c}">${c==='G'&&gOn()&&S.live<3?`<span class="agh">${AG()}G</span>`:c}</th>`).join('')}</tr></thead><tbody>`;
  for(let r=1;r<=rows;r++){h+=`<tr><th class="${cell.slice(1)==r&&!live&&!ch||inR(2,r)?'hot':''}">${r}</th>`;
    for(let c=0;c<cols;c++){const k=COL[c]+r;let v='',cl='';
      if(r===1){v=show(k);cl='hd';if(c===6&&gOn()){v='Change from decade before';cl+=S.live<3?' agf':''}}
      else if(R[r-2]&&c<6){v=show(k);if(!c)cl='tx'}
      else if(c===6&&gOn()&&r<=8){if(r-2<n){{const u=val('C'+r),w=val('C'+(r-1));v=r<3?'':typeof u==='number'&&typeof w==='number'?(u-w<0?'−':'+')+Math.abs(u-w).toFixed(2):'#VALUE!'}cl=S.live<3?'agf':''} }
      else if(r===10&&c===0&&S.cells.A10===undefined){if(!phone()){v=sample(k);cl='tx note'}}
      else if(S.cells[k]!==undefined){v=show(k);if(typeof val(k)==='string')cl='tx2'}
      if(k===cell&&!rng&&!ch&&!live)cl+=' sel';if(inR(c,r))cl+=' rg'+(r===2?' t':'')+(r===8?' b':'');if(src_(c,r))cl+=' srcc';
      if(live&&S.live<2&&k===cell)cl+=' wr';
      h+=`<td id="${k}" class="${cl}" ${!live?`data-act="cell:${k}"`:''}>${v}</td>`}h+='</tr>'}
  h+='</tbody></table>';
  const ref=rng?'C2:C8':ch?'Chart':cell,fx=rng?'7 cells':ch?'Rates from A2:C8, intervals from D2:D8':live?(n>1||S.live>=2?'=C3-C2, then the same down the column':'') : String(raw(cell)).replace(/</g,'&lt;');
  const tip=rng?selBar():'';
  const chart=ch?`<div class="chart own" id="chart"><div class="ct"><b>Growth rate by decade (ppm per year)</b></div><svg viewBox="-28 -14 330 190" class="cfig" role="img" aria-label="Bar chart of growth rate by decade">${bars(296,156,R.map((x,i)=>{const v=val('C'+(i+2)),e=val('D'+(i+2));return [val('A'+(i+2)),typeof v==='number'?v:0,typeof e==='number'?e:0]}))}</svg>${'<u></u>'.repeat(4)}</div><div class="fbar" id="fbar" role="toolbar" aria-label="Selected chart">${T('A2:D8','noop',{i:'table'})}${B('message-square-plus','Comment','noop')}<i></i>${T('Ask CLIO to change it','ask')}</div>`:'';
  const stat=rng?(l=>`<span>Average ${(l.reduce((x,y)=>x+y,0)/l.length).toFixed(2)}</span><span>Lowest ${Math.min(...l).toFixed(2)}</span><span>Highest ${Math.max(...l).toFixed(2)}</span><span>${l.length} cells</span>`)(range_()):'';
  const big=phone()&&s==='rest'?`<div class="cedit"><div class="ce1"><b>${S.cell}</b><span>${HEADS[COL.indexOf(S.cell[0])]||''}${R[+S.cell.slice(1)-2]?', '+R[+S.cell.slice(1)-2][0]:''}</span><span class="sp"></span>${T('0.00','noop',{caret:1})}</div><div class="cf" role="textbox" contenteditable="true" aria-label="Cell content" id="cf">${String(raw(S.cell)).replace(/</g,'&lt;')}</div></div>`:'';
  return toolboxed(`<div class="fx" ${big?'hidden':''}><b>${ref}</b><span class="ff" id="ff" ${s==='rest'?'contenteditable="true" role="textbox" aria-label="Cell content" spellcheck="false"':''}>${fx||'&nbsp;'}</span></div><div class="wbody sh"><div class="gscroll" id="gs">${h}</div><div class="layer" id="layer">${tip}${chart}${live?liveCard():''}</div>${askBox()}</div>${big}`)+sheetTabs(stat);
}

const toolboxed=h=>`<div class="swrap">${toolbox()}${h}</div>`;
const sheetTabs=stat=>`<div class="tabs2" role="tablist" aria-label="Sheets"><button role="tab" aria-selected="true">Rates by decade</button><button role="tab" aria-selected="false" data-act="noop">annual</button><button role="tab" aria-selected="false" data-act="noop">data</button>${B('plus','New sheet','noop')}<span class="sp"></span><span class="st">${stat}</span></div>`;
/* ---------- frame ---------- */
const railL=()=>`<nav class="rail" aria-label="CLIO">${LOGO}${['bell','laptop','square-pen','search','activity','cpu'].map((x,i)=>`<span class="ri ${i===1?'on':''} ${i===2?'gn':''}">${ic(x)}</span>`).join('')}<span class="sp"></span>${['archive','server','sliders-vertical'].map(x=>`<span class="ri">${ic(x)}</span>`).join('')}</nav>`;
const railR=()=>`<nav class="rail r" aria-label="Workspace tools">${['folder','paperclip','package','activity','history','calendar-clock','bot'].map(x=>`<span class="ri">${ic(x)}</span>`).join('')}<hr>${['terminal','globe'].map(x=>`<span class="ri">${ic(x)}</span>`).join('')}</nav>`;
const viewer=()=>S.fmt==='doc'?docView():S.fmt==='slides'?slidesView():sheetView();
function bench(){return `<section class="bench" aria-label="Workbench">${phone()?'':`<div class="wtabs"><span class="wt">${ic('folder')}Files</span><span class="wt on">${ic(FMT[S.fmt].i)}<span>${fileName()}</span>${ic('x','car')}</span><span class="sp"></span>${B(full()?'minimize-2':'maximize-2',full()?'Back beside the conversation':'Full width',full()?'w:docked':'w:full')}</div>`}${toolbar()}<div class="view ${S.fmt}">${viewer()}</div></section>`;}
let timers=[];const after=(t,f)=>timers.push(setTimeout(f,t));
function render(keep){
  document.documentElement.dataset.theme=S.theme;S.editing=null;
  const root=document.getElementById('root'),sc=keep&&(document.querySelector('.canvas')||{}).scrollTop;
  root.innerHTML=demoStrip()+`<main class="mock ${S.w}"><div class="app ${S.w} s-${S.state}">${phone()||full()?'':railL()+convo()}${bench()}${phone()||full()?'':railR()}${S.state==='present'&&S.fmt==='slides'?present():''}</div></main>`;
  const c=document.querySelector('.canvas');if(c&&sc)c.scrollTop=sc;
  const m=document.querySelector('.msgs');if(m)m.scrollTop=1e5;
  const gs=document.getElementById('gs');if(gs&&S.state==='live')gs.scrollLeft=9999;loadEdits();layout();drawBar();const sl=document.querySelector('.strip2 .cur');if(sl)sl.scrollIntoView({block:'nearest',inline:'nearest'});
}
/* ---------- typing: the text really takes it, and undo takes it back ---------- */
const ED={},HI={};let lastT=0,lastK='',mouse=false;
const grp=()=>S.fmt!=='doc'?S.fmt:['rest','text','print','scroll','menus','select'].includes(S.state)?'base':S.state;
const roots=()=>[...document.querySelectorAll('.bench [data-e]')];
const root=k=>document.querySelector(`.bench [data-e="${k}"]`);
const hasSel=()=>!!(S.sel&&S.sel.a!==S.sel.b&&S.fmt!=='sheet');
function saveRoot(el){(ED[grp()]??={})[el.dataset.e]=el.innerHTML;if(S.fmt==='slides'){const t=document.querySelector('.strip2 .cur .ts');if(t){const z=t.firstElementChild.style.transform;t.innerHTML=noIds(el.outerHTML).replace(/ data-e="\w+"/,'');t.firstElementChild.style.transform=z}}}
function loadEdits(){const g=ED[grp()];if(g)roots().forEach(el=>{if(g[el.dataset.e]!==undefined&&!(S.state==='live'&&S.fmt==='slides'&&el.dataset.e==='where'))el.innerHTML=g[el.dataset.e]});
  if(S.state==='review')[1,2,3].forEach(i=>{const e=document.getElementById('c'+i);if(!e)return;e.classList.toggle('cur',curCh()===i);if(S.ch[i])e.replaceWith(S.ch[i]==='kept'?TXT[i][1]:TXT[i][0])});
  restoreSel();}
/* a place in the text, as a count of characters, so it survives redrawing */
function offs(el,node,o){const w=document.createRange();w.selectNodeContents(el);try{w.setEnd(node,o)}catch{return 0}return w.toString().length;}
function spot(el,n){const w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);let t,l=null;while(t=w.nextNode()){l=t;if(n<=t.length&&!(n===t.length&&false))return [t,n];n-=t.length}return l?[l,l.length]:[el,0];}
function readSel(){const s=getSelection();if(!s.rangeCount)return;const g=s.getRangeAt(0),el=(g.commonAncestorContainer.nodeType===1?g.commonAncestorContainer:g.commonAncestorContainer.parentElement)?.closest('.bench [data-e]');if(el)S.sel={k:el.dataset.e,a:offs(el,g.startContainer,g.startOffset),b:offs(el,g.endContainer,g.endOffset)};}
let muted=0;
function restoreSel(){if(!S.sel||S.ask||S.fmt==='sheet')return;const el=root(S.sel.k);if(!el||el.contentEditable!=='true')return;muted=Date.now()+60;el.focus({preventScroll:true});const g=document.createRange();g.setStart(...spot(el,S.sel.a===S.sel.b?S.sel.a:S.sel.a+.0));g.setEnd(...spot(el,S.sel.b));
  /* a start that falls at the very end of one run belongs to the next */
  if(S.sel.a!==S.sel.b&&g.startContainer.nodeType===3&&g.startOffset===g.startContainer.length){const w=document.createTreeWalker(el,NodeFilter.SHOW_TEXT);let t,f=0;while(t=w.nextNode()){if(f){g.setStart(t,0);break}if(t===g.startContainer)f=1}}
  const s=getSelection();s.removeAllRanges();s.addRange(g);}
function pick(node){const el=node.closest('[data-e]'),g=document.createRange();g.selectNodeContents(node);S.sel={k:el.dataset.e,a:offs(el,g.startContainer,g.startOffset),b:offs(el,g.endContainer,g.endOffset)};restoreSel();}
const liveRange=()=>{const s=getSelection();return S.sel&&s.rangeCount&&s.getRangeAt(0).startContainer.parentElement?.closest?.('.bench [data-e]')?s.getRangeAt(0):null;};
const blocks=()=>{const g=liveRange(),el=g&&root(S.sel.k);return el?[...el.querySelectorAll('p,h1,h2,h3,li,td,th')].filter(x=>g.intersectsNode(x)&&!x.closest('.figw')):[];};
const slashText=()=>{if(!S.slash)return'';const b=blocks()[0];return b?b.textContent:'/';};
/* undo and redo over whole steps: a burst of typing, or one command */
const copy=()=>S.fmt==='sheet'?{c:{...S.cells}}:{h:Object.assign({...ED[grp()]},Object.fromEntries(roots().map(e=>[e.dataset.e,e.innerHTML]))),s:S.sel&&{...S.sel}};
function snap(){const h=HI[grp()]??={u:[],r:[]};h.u.push(copy());if(h.u.length>80)h.u.shift();h.r=[];}
function unre(from,to){const h=HI[grp()];if(!h||!h[from].length)return toast(from==='u'?'Nothing to undo':'Nothing to redo');h[to].push(copy());const x=h[from].pop();lastK='';if(x.c){S.cells=x.c;return render(1)}ED[grp()]=x.h;S.sel=x.s||S.sel;render(1);}
/* apply one property to the chosen words: let the browser split the runs, then put our own value in */
function mark(cmd,mk,find,set){document.execCommand('styleWithCSS',false,true);document.execCommand(cmd,false,mk);root(S.sel.k).querySelectorAll('[style]').forEach(e=>{if(find(e.style))set(e)});}
const fam=n=>FONTS.find(x=>x[0]===n)[1].replace(/"/g,"'");
const STC={'Title':'as-t','Heading 1':'as-1','Heading 2':'as-2','Heading 3':'as-3','Body':'as-p','Caption':'as-c','Bulleted list':'as-b','Numbered list':'as-n','Quote':'as-q'};
function slideBox(){if(S.state==='shape'&&!hasSel())return document.querySelector('#sbox #shp');const g=liveRange();let e=g&&(g.startContainer.nodeType===1?g.startContainer:g.startContainer.parentElement);if(!e||!e.closest('#sbox'))return null;while(e.parentElement&&!e.parentElement.matches('.slide,.k3,.sites,.g4,.ms,.two,.two>div,#sbox'))e=e.parentElement;return e;}
function readFx(){const g=liveRange(),x={};if(S.fmt==='sheet')return S.fx;const at=g&&(g.startContainer.nodeType===1?g.startContainer:g.startContainer.parentElement);
  if(g)for(const[k,c]of[['bold','bold'],['italic','italic'],['under','underline'],['strike','strikeThrough']])x[k]=document.queryCommandState(c);
  if(S.fmt==='slides'){const b=slideBox();if(b){x.font=b.dataset.f;x.size=b.dataset.z;x.color=b.dataset.c;x.align=b.style.textAlign||undefined;if(!hasSel()){x.bold=b.style.fontWeight==='700';x.italic=b.style.fontStyle==='italic'}}return x;}
  if(!at)return x;const n=s=>at.closest(s);x.font=n('[data-f]')?.dataset.f;x.size=n('[data-z]')?.dataset.z;x.color=n('[data-c]')?.dataset.c;x.hl=n('[data-h]')?.dataset.h;x.link=!!n('a');
  const b=blocks()[0];if(b){x.align=b.style.textAlign||undefined;const c=Object.entries(STC).find(y=>b.classList.contains(y[1]));x.style=c?c[0]:b.tagName==='H1'?'Title':b.tagName==='H2'?'Heading 1':b.tagName==='LI'?'Bulleted list':b.classList.contains('capt')?'Caption':'Body'}return x;}
function setBlock(st){blocks().forEach(b=>{const on=b.classList.contains(STC[st])&&/list/.test(st);Object.values(STC).forEach(c=>b.classList.remove(c));if(!on)b.classList.add(STC[st])});}
function boxSet(k,v){const b=slideBox();if(!b)return;if(k==='font'){b.dataset.f=v;b.style.fontFamily=fam(v)}if(k==='size'){b.dataset.z=v;b.style.zoom=Math.max(.5,Math.min(1.35,v/28))}if(k==='color'){b.dataset.c=v;[b,...b.querySelectorAll('b,span')].forEach(e=>e.style.color=v?`var(--category-${v})`:'')}if(k==='align')b.style.textAlign=v;if(k==='bold')b.style.fontWeight=b.style.fontWeight==='700'?'':'700';if(k==='italic')b.style.fontStyle=b.style.fontStyle==='italic'?'':'italic';}
/* every button on the bar and in the toolbox ends here */
function edit(k,v){if(S.fmt==='sheet')return false;const box=S.fmt==='slides'&&slideBox(),words=hasSel();if(!box&&!liveRange()){toast('Click in the text first');return true}
  snap();lastK='';
  if(box&&(['font','size','color','align'].includes(k)||!words))boxSet(k,v);
  else if(['bold','italic','under','strike'].includes(k)){document.execCommand('styleWithCSS',false,true);document.execCommand({bold:'bold',italic:'italic',under:'underline',strike:'strikeThrough'}[k])}
  else if(k==='font')mark('fontName','zz',s=>s.fontFamily==='zz',e=>{e.dataset.f=v;e.style.fontFamily=v==='Calibri'?'inherit':fam(v)});
  else if(k==='size')mark('fontSize','7',s=>s.fontSize==='xxx-large',e=>{e.dataset.z=v;e.style.fontSize=(v/11).toFixed(3)+'em'});
  else if(k==='color')mark('foreColor','#010203',s=>s.color==='rgb(1, 2, 3)',e=>{e.dataset.c=v;e.style.color=v?tint(v):'inherit'});
  else if(k==='hl')mark('hiliteColor','#010204',s=>s.backgroundColor==='rgb(1, 2, 4)',e=>{e.dataset.h=v;e.style.backgroundColor=v?`color-mix(in oklab,var(--category-${v}) 34%,transparent)`:'transparent'});
  else if(k==='link')document.execCommand(readFx().link?'unlink':'createLink',false,'#');
  else if(k==='clear'){document.execCommand('removeFormat');document.execCommand('unlink');blocks().forEach(b=>b.style.textAlign='')}
  else if(k==='align')blocks().forEach(b=>b.style.textAlign=v);
  else if(k==='style')setBlock(v);
  else if(k==='indent')blocks().forEach(b=>{const n=Math.max(0,(parseInt(b.style.marginLeft)||0)+24*v);b.style.marginLeft=n?n+'px':''});
  const el=root(box?box.closest('[data-e]').dataset.e:S.sel.k);readSel();saveRoot(el);return true;}
function eatSlash(){const b=blocks()[0];S.slash=false;if(!b||b.textContent[0]!=='/')return b;b.innerHTML='<br>';const g=document.createRange();g.setStart(b,0);const s=getSelection();s.removeAllRanges();s.addRange(g);readSel();return b;}
function insert(what){if(!liveRange())return toast('Click where it should go first');snap();const b=eatSlash()||blocks()[0],el=root(S.sel.k);if(!b)return;
  const h=what==='table'?'<div class="tblo"><div class="tblw"><table class="dt"><thead><tr><th>Column</th><th>Column</th><th>Column</th></tr></thead><tbody><tr><td>–</td><td>–</td><td>–</td></tr><tr><td>–</td><td>–</td><td>–</td></tr></tbody></table></div></div>':what==='break'?'<div class="pbk in" contenteditable="false"><span>Page break</span></div>':'<div class="picslot" contenteditable="false">A picture goes here. In the product you choose a file.</div>';
  b.insertAdjacentHTML('afterend',h+(b.nextElementSibling?'':'<p><br></p>'));if(!b.textContent.trim())b.remove();saveRoot(el);}
/* the bar, or the insert list, beside the words it belongs to */
function drawBar(){const slot=document.getElementById('slot');if(!slot||S.fmt==='sheet')return;const shape=S.state==='shape'&&!hasSel(),on=(hasSel()||shape)&&S.state!=='history'&&!S.ask;
  if(on||S.fmt==='doc')S.fx=readFx();
  slot.innerHTML=S.slash?insertMenu():on?(S.fmt==='slides'?`<div class="hnd ${shape?'':'in'} ${!shape&&S.sm&&S.sm!=='more'?'hot':''}" id="hnd">${shape?'<u></u>'.repeat(8):''}</div>`:'')+selBar():'';
  document.querySelector('.toolbox')?.classList.toggle('back',on&&!S.tm);
  const st=document.querySelector('.toolbox .sty span');if(st&&S.fmt==='doc'&&!S.tm)st.textContent=S.fx.style||'Body';
  if(on&&phone()&&S.sm&&S.fmt==='doc'){const g=liveRange(),c=document.querySelector('.canvas');if(g&&c){c.style.paddingBottom='520px';c.scrollTop+=g.getBoundingClientRect().top-c.getBoundingClientRect().top-90}}
  place();}
document.addEventListener('selectionchange',()=>{if(Date.now()<muted||S.fmt==='sheet')return;const was=hasSel();const g=getSelection();if(!g.rangeCount||!g.anchorNode||!(g.anchorNode.nodeType===1?g.anchorNode:g.anchorNode.parentElement)?.closest?.('.bench [data-e]'))return;readSel();if(mouse)return;if(!hasSel())S.sm=null;if(was||hasSel()||S.slash)drawBar();else{S.fx=readFx();const st=document.querySelector('.toolbox .sty span');if(st&&!S.tm)st.textContent=S.fx.style||'Body'}});
document.addEventListener('mousedown',e=>{if(e.target.closest('.toolbox button,.fbar button,.menu button,.toolwrap .tab'))e.preventDefault();else if(e.target.closest('[data-e]')){mouse=true;if(S.slash){S.slash=false;drawBar()}if(S.state==='shape')S.state='words'}});
document.addEventListener('mouseup',()=>{if(!mouse)return;mouse=false;setTimeout(()=>{readSel();if(!hasSel())S.sm=null;drawBar()},0)});
document.addEventListener('beforeinput',e=>{const el=e.target.closest?.('.bench [data-e]');if(!el)return;if(/^history/.test(e.inputType)){e.preventDefault();return unre(e.inputType==='historyUndo'?'u':'r',e.inputType==='historyUndo'?'r':'u')}
  const k=grp()+el.dataset.e+e.inputType.slice(0,6);if(Date.now()-lastT>900||k!==lastK||/Paragraph|Cut|Paste/.test(e.inputType))snap();lastT=Date.now();lastK=k;});
document.addEventListener('input',e=>{const el=e.target.closest?.('.bench [data-e]');if(el){readSel();if(S.slash&&slashText()[0]!=='/')S.slash=false;else if(S.fmt==='doc'&&e.data==='/'&&blocks()[0]?.textContent==='/')S.slash=true;saveRoot(el);drawBar();return}
  if(e.target.id==='ff'||e.target.id==='cf'){S.cells[S.cell]=e.target.textContent;const d=document.getElementById(S.cell);if(d)d.textContent=e.target.textContent}});
document.addEventListener('paste',e=>{if(e.target.closest?.('[contenteditable=true]')){e.preventDefault();document.execCommand('insertText',false,e.clipboardData.getData('text/plain'))}});
document.execCommand('defaultParagraphSeparator',false,'p');
/* cells */
function startCell(k,t){if(S.editing===k)return;const d=document.getElementById(k);if(!d||S.state!=='rest')return;S.editing=k;d.textContent=t??raw(k);d.contentEditable='true';d.classList.add('ed1');d.focus();const g=document.createRange();g.selectNodeContents(d);g.collapse(false);const s=getSelection();s.removeAllRanges();s.addRange(g);}
function endCell(ok,dc=0,dr=0){const k=S.editing;if(!k)return;const t=document.getElementById(k).textContent.trim();S.editing=null;if(ok&&t!==String(raw(k))){snap();S.cells[k]=t}move(dc,dr);}
function move(dc,dr){S.cell=COL[Math.max(0,Math.min(6,COL.indexOf(S.cell[0])+dc))]+Math.max(1,Math.min(16,+S.cell.slice(1)+dr));render(1);}
document.addEventListener('dblclick',e=>{const d=e.target.closest('.grid2 td');if(d)startCell(d.id)});
document.addEventListener('focusin',e=>{if(e.target.id==='ff'||e.target.id==='cf')snap()});
document.addEventListener('focusout',e=>{if(e.target.id==='ff'||e.target.id==='cf')setTimeout(()=>{if(!S.editing)render(1)},0)});
/* ---------- layout and place ---------- */
/* put pages and slides at the size of their panel, and floating parts beside what they belong to */
function layout(){
  if(S.state==='range')document.querySelectorAll('td.rg').forEach(e=>{e.style.cssText=fxCss();if(S.fx.hl)e.style.background=`color-mix(in oklab,var(--category-${S.fx.hl}) 34%,transparent)`});
  const d=document.getElementById('doc'),c=document.querySelector('.canvas');
  if(d&&d.classList.contains('page')){const land=d.classList.contains('land'),w=land?771:596,z=Math.min(1.32,(c.clientWidth-(phone()?16:72))/w);document.querySelectorAll('.doc.page').forEach(x=>{x.style.zoom=z});}
  const fit=(id,box,px,py)=>{const b=document.getElementById(id);if(!b)return;const p=box||b.parentElement,z=Math.min((p.clientWidth-px)/960,(p.clientHeight-py)/540);b.style.width=960*z+'px';b.style.height=540*z+'px';b.firstElementChild.style.transform=`scale(${z})`;};
  fit('sbox',document.getElementById('stage'),phone()?20:full()?90:36,phone()?30:S.state==='live'?110:40);fit('pbox',document.querySelector('.app'),0,0);
  document.querySelectorAll('.tw').forEach(t=>{t.firstElementChild.firstElementChild.style.transform=`scale(${t.clientWidth/960})`});
  document.querySelectorAll('.tblw').forEach(t=>{const f=()=>t.parentElement.classList.toggle('over',t.scrollWidth-t.clientWidth-t.scrollLeft>4);t.onscroll=f;f()});
  place();
}
function place(){
  const tme=document.getElementById('tmenu');if(tme&&!phone()){const b=document.querySelector(`.toolbox [data-act="tm:${S.tm}"]`)||document.querySelector('.toolbox .tb'),w=tme.parentElement.getBoundingClientRect(),q=b.getBoundingClientRect();tme.style.left=Math.max(8,Math.min(w.width-tme.offsetWidth-8,q.left-w.left-3))+'px';tme.style.top=q.bottom-w.top+6+'px'}
  const L=document.getElementById('layer');if(!L)return;const host=L.parentElement,hb=host.getBoundingClientRect(),top=host.scrollTop,W=host.clientWidth;
  const box=e=>{const r=e.getBoundingClientRect();return{l:r.left-hb.left,t:r.top-hb.top+top,r:r.right-hb.left,b:r.bottom-hb.top+top,w:r.width,h:r.height}};
  const $=i=>document.getElementById(i),put=(e,l,t)=>{e.style.left=Math.max(8,Math.min(W-e.offsetWidth-8,l))+'px';e.style.top=t+'px'};
  const page=$('doc')&&box($('doc')),sen=$('sen')&&box($('sen'));
  const fb=$('fbar'),gR=(S.fmt!=='sheet'&&hasSel()||S.slash)&&liveRange(),rc=gR&&gR.getBoundingClientRect(),rb=gR&&(rc.width||rc.height)?box(gR):null;
  const sub=()=>{const m=$('smenu');if(!m||phone())return;const b=box(document.querySelector(`#fbar [data-act="sm:${S.sm}"]`)||fb);put(m,b.l-3,b.b+7)};
  if(fb&&S.fmt==='doc'&&rb&&!phone()){const up=rb.t-fb.offsetHeight-8-top>54;put(fb,rb.l+rb.w/2-fb.offsetWidth/2,up?rb.t-fb.offsetHeight-8:rb.b+8);sub()}
  if($('ins')&&blocks()[0]){const b=box(blocks()[0]);put($('ins'),b.l-4,b.b+6);const over=b.b+14+$('ins').offsetHeight-top-host.parentElement.clientHeight;if(host.classList.contains('canvas')&&over>0&&!S.insScrolled){S.insScrolled=1;host.scrollTop+=over;return place()}}
  if($('mark')&&$('met')){const m=$('mark'),p=box($('met'));m.style.left=(p.l-(phone()?10:13))+'px';m.style.top=p.t+'px';m.style.height=p.h+'px';}
  const lc=$('lcard');
  if(lc){let b=null;if(S.fmt==='doc'){b=box($('met'));put(lc,b.r-lc.offsetWidth,b.b+8);}
    else if(S.fmt==='slides'){b=box($('sbox'));put(lc,b.l+(b.w-lc.offsetWidth)/2,b.b+10);}
    else{b=box($('G8')||$('grid'));put(lc,b.r-lc.offsetWidth,b.b+10);}}
  if($('rcard')&&$('c'+curCh())){const b=box($('c'+curCh()));put($('rcard'),b.l,b.b+8);}
  document.querySelectorAll('.mk').forEach(m=>{if(!$(m.dataset.for)||!$('met'))return m.remove();const b=box($(m.dataset.for)),p=$('doc')&&box($('doc'));m.style.left=(phone()?2:p.l+(box($('met')).l-p.l)/2-9)+'px';m.style.top=b.t+'px'});
  const ci=$('cicon');if(ci&&sen){ci.style.left=(phone()?W-30:page.r-(full()?50:42))+'px';ci.style.top=sen.t-2+'px';
    const t=$('thr');if(t&&!S.resolved){if(phone()){t.classList.add('sheetup')}else if(full()){put(t,page.r+4,sen.t-14)}else put(t,page.r-t.offsetWidth-8,sen.b+10)}else if(t)t.remove();}
  if($('alt')&&sen)put($('alt'),phone()?8:sen.l,sen.b+9);
  if($('hnd')&&slideBox()){const b=box(slideBox()),h=$('hnd');h.style.cssText=`left:${b.l-1}px;top:${b.t-1}px;width:${b.w}px;height:${b.h}px`;if(!phone()){put(fb,b.l+b.w/2-fb.offsetWidth/2,b.b+12);sub()}}
  if(S.fmt==='sheet'){const gs=$('gs');
    if(S.state==='range'){const b=box($('C2')),e=box($('C8'));if(!phone()){put(fb,b.l-60,e.b+10);sub()}}
    if(S.state==='chart'){const b=box($(phone()?'A10':'B11')),c=$('chart');put(c,b.l+8,b.t+34);put(fb,c.offsetLeft,c.offsetTop-fb.offsetHeight-6);}}
}
/* ---------- CLIO working, live ---------- */
const still=()=>matchMedia('(prefers-reduced-motion: reduce)').matches;
function play(){
  timers.forEach(clearTimeout);timers=[];S.live=0;S.stp=0;if(S.state!=='live')return render();delete ED[grp()==='live'?'live':'-'];
  const mid=S.hold==='mid',done=S.hold==='done';
  if(S.fmt==='doc'){
    if(done||still()&&!mid){S.live=2;render();fillDoc(2,1);showCard();return}
    S.live=1;render();fillDoc(0,0);
    const c=document.querySelector('.canvas'),mt=document.getElementById('met').getBoundingClientRect(),cb=c.getBoundingClientRect();if(mt.bottom>cb.bottom-150)c.scrollTop+=mt.bottom-cb.bottom+160;
    if(mid){fillDoc(1,.55);return}
    /* the person types, pauses, and CLIO's sentence lands whole; twice */
    const n=MINE.length,half=11,type=(i,to,then)=>{fillDoc(S.landed||0,i/n);if(i<to)after(75,()=>type(i+1,to,then));else after(1100,then)};
    S.landed=0;after(600,()=>type(0,half,()=>{S.landed=1;fillDoc(1,half/n);after(900,()=>type(half,n,()=>{S.landed=2;fillDoc(2,1);after(900,()=>{S.live=2;const st=c.scrollTop;render(1);document.querySelector('.canvas').scrollTop=st;fillDoc(2,1);showCard()})}))}));
  }else{
    const N=S.fmt==='slides'?4:7;
    if(done||still()&&!mid){S.live=2;render();return}
    S.live=1;if(mid){S.stp=S.fmt==='slides'?2:4;render();return}
    render();let i=0;const tick=()=>{i++;S.stp=i;if(i<=N){render(1);after(S.fmt==='slides'?900:520,tick)}else{S.live=2;render(1)}};after(700,tick);
  }
}
const MINE=' Figure 1b shows each interval.';
function showCard(){const e=document.getElementById('lcard'),c=document.querySelector('.canvas');if(!e||!c)return;const d=e.getBoundingClientRect().bottom-c.getBoundingClientRect().bottom+20;if(d>0)c.scrollTop+=d}
function fillDoc(k,b){
  const el=document.getElementById('live'),m=document.getElementById('mine');if(!el)return;const t=TXT[2][1],cutAt=t.indexOf(' The last'),two=[t.slice(0,cutAt),t.slice(cutAt)];
  const want=two.slice(0,k).map((x,i)=>`<span class="new ${i===k-1&&S.live===1?'arr':''}">${x}</span>`).join('');if(el.innerHTML!==want)el.innerHTML=want;
  m.innerHTML=MINE.slice(0,Math.round(MINE.length*Math.min(1,b)))+(S.live===1?'<span class="caret me"></span>':'');
  place();
}
function enter(){S.sel=null;S.slash=false;S.alt=null;if(S.fmt==='doc'){if(S.state==='rest')S.view='page';else if(['text','print'].includes(S.state))S.view=S.state;else if(S.state==='theirs')S.view='text';else if(S.view==='print')S.view='page'}S.insScrolled=0;S.fx={};S.tm=null;S.sm=null;S.fold=S.state==='scroll';S.menu=S.state==='menus'?(S.menu||'download'):null;S.ask=false;S.cc=false;S.ch={};S.cur=1;S.ver=S.state==='history'?4:S.ver;S.resolved=S.state==='comment'?false:S.resolved;if(S.fmt==='slides'&&['shape','words','notes'].includes(S.state))S.slide=0;if(S.fmt==='slides'&&S.state==='live')S.slide=4;if(S.fmt==='slides'&&!S.init)S.slide=S.state==='live'?4:S.state==='rest'||S.state==='present'?1:0;S.init=1;play();if(S.state==='review'&&phone())scrollCur();if(S.state==='scroll'){const c=document.querySelector('.canvas'),q=document.querySelectorAll('.capt')[0];c.scrollTop+=q.getBoundingClientRect().top-c.getBoundingClientRect().top-90}
  if(S.state==='select'){pick(document.getElementById('sen'));drawBar()}if(S.state==='words'){pick(document.querySelector('#sbox #wrd'));drawBar()}
  if(S.state==='insert'){pick(document.getElementById('slash'));S.sel.a=S.sel.b;S.slash=true;restoreSel();drawBar()}}
const go=(s)=>{if(s==='print'&&S.fmt==='slides')s='rest';if(!ST[S.fmt].some(x=>x[0]===s)){if(s==='history'||s==='comment'){toast(s==='history'?'Versions open the same way as in the document':'Comments work the same way as in the document');return}s='rest'}S.state=s;S.hold=null;enter();};
function toast(t){document.querySelectorAll('.toast').forEach(x=>x.remove());const e=document.createElement('div');e.className='toast';e.setAttribute('role','status');e.textContent=t;document.querySelector('.app').append(e);setTimeout(()=>e.remove(),2200);}
const settle=(v,i)=>{i=i||curCh();if(!i)return;S.ch[i]=v;S.cur=openCh().find(x=>x>i)||openCh()[0]||0;render(1);scrollCur();};
function scrollCur(){const e=document.getElementById('c'+curCh()),c=document.querySelector('.canvas');if(!e||!c)return;const r=e.getBoundingClientRect(),b=c.getBoundingClientRect();if(r.bottom>b.bottom-190)c.scrollTop+=r.bottom-b.bottom+200;if(phone()&&S.ab.review==='B'){c.style.paddingBottom='560px';c.scrollTop+=r.top-b.top-60;return}if(r.top<b.top+40)c.scrollTop-=b.top+60-r.top;}
function act(a,el){
  const [k,x,y]=a.split(':');
  if(k==='fmt'){S.fmt=x;S.state='rest';S.slide=1;S.hold=null;return enter()}
  if(k==='state')return go(x);
  if(k==='w'){S.w=x;if(S.fmt==='doc'&&x==='phone'&&S.view==='page'){S.view='text';if(S.state==='rest')S.state='text'}return render(1)}
  if(k==='view'){if(S.fmt==='sheet')return go(x==='print'?'print':'rest');S.view=x;if(['rest','text','print'].includes(S.state))S.state=x==='page'?'rest':x;const q=S.sel;render(1);S.sel=q;return}
  if(k==='undo')return unre('u','r');
  if(k==='redo')return unre('r','u');
  if(k==='alt'){snap();if(x==='use'){const e=document.getElementById('sen');e.textContent=SAY.clio;e.className='';saveRoot(e.closest('[data-e]'))}else{const e=document.getElementById('sen');e.className='';saveRoot(e.closest('[data-e]'))}S.alt=x;render(1);return toast(x==='use'?'CLIO’s sentence is in. Undo brings yours back.':'Yours stays.')}
  if(k==='ins'){S.tm=null;if(x==='picture'||x==='table'||x==='break')insert(x);render(1);return}
  if(k==='blk'){S.tm=null;if(S.slash){snap();eatSlash()}edit('style',x);return render(1)}
  if(k==='indent'){S.tm=null;edit('indent',+x);return render(1)}
  if(k==='fnc'){S.tm=null;render(1);return startCell(S.cell,'='+x+'(C2:C8)')}
  if(k==='theme'){S.theme=S.theme==='dark'?'light':'dark';if(S.state==='live'&&S.live<2){timers.forEach(clearTimeout);S.live=2}render(1);if(S.state==='live'&&S.fmt==='doc')fillDoc(2,1);return}
  if(k==='ab'){S.ab[x]=y;S.hold=null;S.ch={};render();if(S.state==='review')scrollCur();return}
  if(k==='replay'){for(const g in ED)delete ED[g];for(const g in HI)delete HI[g];S.cells={};S.hold=null;S.resolved=false;S.replies=[];return enter()}
  if(k==='replay0'){S.hold=null;S.ch={};S.cur=1;if(k==='replay0'){S.live=2;render(1);return S.fmt==='doc'&&fillDoc(2,1)}return play()}
  if(k==='stop'){timers.forEach(clearTimeout);S.live=2;render(1);if(S.fmt==='doc')fillDoc(2,1);return}
  if(k==='menu'){S.menu=S.menu===x?null:x;return render(1)}
  if(k==='close'){S.menu=null;if(S.state==='insert')return go('rest');return render(1)}
  if(k==='cur'){S.cur=+x;render(1);return scrollCur()}
  if(k==='next'||k==='prev'){const o=openCh(),i=o.indexOf(curCh());S.cur=o[(i+(k==='next'?1:o.length-1))%o.length];render(1);return scrollCur()}
  if(k==='keep'||k==='revert'){if(S.state==='live'){S.live=k==='keep'?3:4;render(1);if(S.fmt==='doc'){fillDoc(2,1);const l=document.getElementById('live');if(k==='revert')l.remove();else l.className='';saveRoot(document.getElementById('met').closest('[data-e]'));place2()}return}return settle(k==='keep'?'kept':'rev',+x||0)}
  if(k==='keepall'||k==='revertall'){openCh().forEach(i=>S.ch[i]=k==='keepall'?'kept':'rev');return render(1)}
  if(k==='askfor'){S.tm=S.sm=null;if(S.slash){eatSlash();S.slash=false}if(S.state==='insert')S.state='rest';S.ask=true;render(1);return}
  if(k==='unfold'){S.fold=false;return render(1)}
  if(k==='tm'){S.sm=null;S.tm=S.tm===x?null:x;return render(1)}
  if(k==='tclose'){S.tm=null;if(S.state==='insert')return go('rest');return render(1)}
  if(k==='tset'){S.tm=null;edit('style',x);return render(1)}
  if(k==='sm'){S.tm=null;S.sm=S.sm===x?null:x;if(S.fmt!=='sheet')return drawBar();return render(1)}
  if(k==='tog'){if(edit(x)){S.sm=null;return drawBar()}S.fx[x]=!S.fx[x];S.sm=null;return render(1)}
  if(k==='fx'){if(S.fmt!=='sheet'){edit(x,y||'');S.sm=S.tm=null;return render(1)}if(x==='clear')S.fx={};else if(x==='link')S.fx.link=!S.fx.link;else S.fx[x]=y||'';S.sm=null;return render(1)}
  if(k==='ask'){S.ask=!S.ask;render(1);const e=document.querySelector('.askbar .askin');if(e)e.focus();return}
  if(k==='cc'){S.cc=!S.cc;render(1);if(S.state==='live'&&S.fmt==='doc')fillDoc(2,1);const e=document.querySelector('.ccb .askin');if(e)e.focus();return}
  if(k==='ccsend'){S.cc=false;render(1);if(S.state==='live'&&S.fmt==='doc')fillDoc(2,1);return toast('In the product this would go to CLIO with the change attached')}
  if(k==='resolve'){S.resolved=true;go('rest');S.resolved=true;render(1);return toast('Thread resolved. It stays in Comments.')}
  if(k==='reply'){const e=document.querySelector('.rep .askin');if(e.textContent.trim()){const d=document.createElement('i');d.textContent=e.textContent.trim();S.replies.push(d.innerHTML)}return render(1)}
  if(k==='ver'){S.ver=+x;return render(1)} if(k==='vf'){S.verFilter=x;return render(1)}
  if(k==='slide'){S.slide=+x;return render(1)} if(k==='notes'){if(S.state==='notes')return go('rest');S.notes=!S.notes;return render(1)}
  if(k==='pn'||k==='pp'){S.slide=Math.max(0,Math.min(deck().length-1,S.slide+(k==='pn'?1:-1)));return render(1)}
  if(k==='pnotes'){S.pn=!S.pn;return render(1)}
  if(k==='cell'){if(S.editing===x)return;if(S.editing){const t=document.getElementById(S.editing).textContent.trim();if(t!==String(raw(S.editing))){snap();S.cells[S.editing]=t}S.editing=null}if(S.cell===x&&S.state==='rest'&&!phone())return;if(S.state!=='rest'){S.state='rest';S.menu=null}S.cell=x;return render(1)}
  if(k==='jump'){if(S.fmt==='slides'){S.slide=4;return render(1)}const e=document.getElementById(S.state==='review'?'c'+curCh():S.state==='knows'?'c1':S.state==='both'?'sen':'live');if(e)e.scrollIntoView({block:'center',behavior:still()?'auto':'smooth'});}
}
const place2=()=>{const m=document.getElementById('mark');if(m)m.remove();place()};
document.addEventListener('click',e=>{const b=e.target.closest('[data-act]');if((S.tm||S.sm)&&!e.target.closest('.menu')&&!(b&&/^(tm|sm):/.test(b.dataset.act))){const t0=S.tm;S.tm=S.sm=null;if(!b){if(t0||S.fmt==='sheet')render(1);return}}if(S.menu&&!e.target.closest('.menu')&&!(b&&b.dataset.act.startsWith('menu'))){S.menu=null;if(!b){render(1);return}}if(b&&b.dataset.act!=='noop')act(b.dataset.act,b);else if(b&&!e.target.closest('.strip'))toast((b.getAttribute('aria-label')||b.textContent.trim())+': not wired in this demo');});
document.addEventListener('change',e=>{if(e.target.matches('[data-sel]')){const[f,s]=e.target.value.split('/');S.fmt=f;S.state=s;S.hold=null;S.init=0;enter()}});
document.addEventListener('keydown',e=>{const ed=e.target.closest&&e.target.closest('[contenteditable],select,input');
  if(e.key==='Escape'){if(S.editing){S.editing=null;return render(1)}if(S.slash){S.slash=false;return drawBar()}if(S.menu||S.ask||S.tm||S.sm){S.menu=S.tm=S.sm=null;S.ask=false;return render(1)}if(hasSel()&&S.fmt!=='sheet'){S.sel.a=S.sel.b;restoreSel();return drawBar()}if(ed&&ed.dataset.e&&!['present'].includes(S.state)){ed.blur();S.sel=null;return}if(S.state!=='rest')return go(S.fmt==='doc'&&S.view==='text'?'text':'rest')}
  const cm=e.ctrlKey||e.metaKey,key=e.key.toLowerCase();
  if(cm&&(key==='z'||key==='y')&&!S.editing){e.preventDefault();return key==='y'||e.shiftKey?unre('r','u'):unre('u','r')}
  if(ed&&ed.dataset.e){const m=cm&&{b:'bold',i:'italic',u:'under'}[key];if(m){e.preventDefault();act('tog:'+m);return}if(cm&&{l:1,e:1,r:1}[key]){e.preventDefault();return act('fx:align:'+{l:'left',e:'center',r:'right'}[key])}if(e.key==='Tab'&&S.fmt==='doc'){e.preventDefault();return act('indent:'+(e.shiftKey?-1:1))}return}
  if(S.editing){if(e.key==='Enter'){e.preventDefault();return endCell(1,0,e.shiftKey?-1:1)}if(e.key==='Tab'){e.preventDefault();return endCell(1,e.shiftKey?-1:1,0)}return}
  if(ed&&(ed.id==='ff'||ed.id==='cf')){if(e.key==='Enter'){e.preventDefault();ed.blur()}return}
  if(ed)return;
  if(e.key==='/'&&S.fmt==='doc'){e.preventDefault();return go('insert')}
  if(S.fmt==='slides'&&(e.key==='ArrowRight'||e.key==='ArrowLeft')&&!e.target.closest('[role=toolbar]')){e.preventDefault();return act(e.key==='ArrowRight'?'pn':'pp')}
  if(S.fmt==='sheet'&&S.state==='rest'&&e.key.startsWith('Arrow')){e.preventDefault();let c=COL.indexOf(S.cell[0]),r=+S.cell.slice(1);if(e.key==='ArrowRight')c=Math.min(6,c+1);if(e.key==='ArrowLeft')c=Math.max(0,c-1);if(e.key==='ArrowDown')r=Math.min(16,r+1);if(e.key==='ArrowUp')r=Math.max(1,r-1);S.cell=COL[c]+r;return render(1)}
  if(S.fmt==='sheet'&&S.state==='rest'&&!cm&&!e.target.closest('button')){if(e.key==='Enter'||e.key==='F2'){e.preventDefault();return startCell(S.cell)}if(e.key==='Delete'||e.key==='Backspace'){e.preventDefault();snap();S.cells[S.cell]='';return render(1)}if(e.key.length===1){e.preventDefault();return startCell(S.cell,e.key)}}
  const tb=e.target.closest&&e.target.closest('[role=toolbar]');if(tb&&/Arrow(Left|Right)/.test(e.key)){const b=[...tb.querySelectorAll('button')],i=b.indexOf(document.activeElement);b[(i+(e.key==='ArrowRight'?1:b.length-1))%b.length].focus()}
  if((e.key==='Enter'||e.key===' ')&&e.target.matches('.chg')){e.preventDefault();act(e.target.dataset.act)}
});
const foldBy=d=>{if(S.fmt!=='doc')return;const c=document.querySelector('.canvas'),w=document.querySelector('.toolwrap');if(!c||!w||S.tm||S.state==='review')return;const f=d>0&&c.scrollTop>40;if(Math.abs(d)>3&&f!==S.fold){S.fold=f;w.classList.toggle('fold',f)}};
addEventListener('wheel',e=>foldBy(e.deltaY),{passive:true});let ty=0;addEventListener('touchstart',e=>ty=e.touches[0].clientY,{passive:true});addEventListener('touchmove',e=>foldBy(ty-e.touches[0].clientY),{passive:true});
addEventListener('resize',()=>{if(small()&&S.w!=='phone')S.w='phone';if(S.state==='live'&&S.live<2&&!S.hold)return layout();render(1);if(S.state==='live'&&S.fmt==='doc')play()});
Promise.all([...document.fonts].map(f=>f.load())).then(()=>{const m=S.menu;if(S.fmt==='doc'&&S.state==='rest'&&S.view==='text')S.state='text';enter();if(forced&&S.fmt==='doc'&&S.view!==forced&&S.state!=='theirs'){S.view=forced;render(1);if(S.state==='select'){pick(document.getElementById('sen'));drawBar()}if(S.state==='scroll'){const c=document.querySelector('.canvas'),q=document.querySelectorAll('.capt')[0];c.scrollTop+=q.getBoundingClientRect().top-c.getBoundingClientRect().top-90}}if(m){S.menu=m;render(1)}if(Q.get('fx'))Q.get('fx').split(',').forEach(x=>act(x));if(Q.get('sm')){S.sm=Q.get('sm');S.fmt==='sheet'?render(1):drawBar()}if(Q.get('tm')){S.tm=Q.get('tm');render(1)}document.body.dataset.ready=1});
