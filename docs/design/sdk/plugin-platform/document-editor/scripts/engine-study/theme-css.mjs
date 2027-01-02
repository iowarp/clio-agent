const V=paper=>`docx-editor,xlsx-editor,.pptxv{--office-background:#1c1b19;--office-foreground:#ece9e2;--office-surface:#242320;--office-border:#3a3834;--office-accent:#d97757;--office-accent-ink:#e59a80;--office-selected:#3a332e;${paper?'--office-paper:#1c1b19;':''}--office-color-scheme:dark;--office-canvas-gridline:#33312d;--office-font:Inter,system-ui,sans-serif}`;
export const PAGE=`body{background:#1c1b19!important;color:#ece9e2}header button{background:#2a2926!important;color:#ece9e2;border-color:#45433e!important}`;
export const HOST=PAGE+V(true);export const PRINT=PAGE+V(false);
// inside the open shadow root; the class names are not a documented hook. Only the flowing view (.dve-paper) is touched.
const base=`.dve-canvas{background:#1c1b19!important}.dve-canvas .ProseMirror{caret-color:#e59a80}
.dve-paper{max-width:760px;margin:0 auto!important;background:transparent!important}
.dve-paper .ProseMirror,.dve-paper .ProseMirror :not(math,math *){font-family:Inter,system-ui,sans-serif!important}`;
export const WORD=base+`.dve-paper{color:#ece9e2!important;color-scheme:dark!important}.dve-paper ::selection{background:#d9775766}`;
// alternative: one filter over the text, undone on pictures
export const FILTER=base+`.dve-paper .ProseMirror{color:#15130f;filter:invert(1) hue-rotate(180deg)}.dve-paper ::selection{background:#8fb8d0}.dve-paper img,.dve-paper .dve-picture>svg,.dve-paper canvas{filter:invert(1) hue-rotate(180deg)}`;
// runs in the page: one rule per colour the document names, matched on the inline style the editor writes
export const MAP=`window.colourMap=(root,P='.dve-paper ')=>{const hsl=(r,g,b)=>{r/=255;g/=255;b/=255;const M=Math.max(r,g,b),m=Math.min(r,g,b),l=(M+m)/2,d=M-m;let h=0,s=0;if(d){s=d/(1-Math.abs(2*l-1));h=M===r?((g-b)/d)%6:M===g?(b-r)/d+2:(r-g)/d+4;h*=60;}return [(h+360)%360,s,l];};
const t=new Set,f=new Set,bd=new Set,lb=new Set;for(const e of root.querySelectorAll(P+'[style]')){const s=e.getAttribute('style');for(const m of s.matchAll(/(^|; )color: (rgb\\([^)]*\\))/g))t.add(m[2]);for(const m of s.matchAll(/background-color: (rgb\\([^)]*\\))/g))f.add(m[1]);for(const m of s.matchAll(/border(?:-[a-z]+)?-color: (rgb\\([^)]*\\))/g))bd.add(m[1]);for(const m of s.matchAll(/(?:solid|double|dashed|dotted) (rgb\\([^)]*\\))/g))lb.add(m[1]);}
const n=c=>c.match(/\\d+/g).map(Number);let css='';
for(const c of t){const [h,s,l]=hsl(...n(c));if(l>0.62)continue;const to=s<0.12?(l<0.2?'inherit':'#b5b1a8'):'hsl('+h+' '+Math.round(Math.min(s,0.7)*100)+'% 74%)';css+=P+'[style*="; color: '+c+'"],'+P+'[style^="color: '+c+'"]{color:'+to+'!important}';}
for(const c of f){const [h,s,l]=hsl(...n(c));if(l>0.97&&s<0.05)css+=P+'[style*="background-color: '+c+'"]{background-color:#1c1b19!important}';else if(l>0.55)css+=P+'[style*="background-color: '+c+'"]{background-color:hsl('+h+' '+Math.round(Math.min(s,0.35)*100)+'% 17%)!important}';}
for(const c of bd){const [h,s,l]=hsl(...n(c));if(l<0.35)css+=P+'[style*="-color: '+c+'"]{border-color:#4a4741!important}';}
for(const c of lb){const [h,s,l]=hsl(...n(c));if(l<0.35||l>0.95)css+=P+'[style*="d '+c+'"],'+P+'[style*="e '+c+'"]{border-color:'+(l>0.95?'transparent':'#8a867c')+'!important}';}return css;};`;
