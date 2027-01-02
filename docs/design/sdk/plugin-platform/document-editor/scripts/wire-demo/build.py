import base64,re,glob,statistics as s,json,os
P='/home/user/gact-tui/node_modules/.pnpm/'
I=glob.glob(P+'lucide-react*/node_modules/lucide-react/dist/esm/icons')[0]+'/'
names=sorted({n for n in re.findall(r"'([a-z0-9-]+)'",open('app.js').read()) if os.path.exists(I+n+'.mjs')})
def node(n):
    t=open(I+n+'.mjs').read()
    m=re.search(r"export \{ default \} from './(.+?)\.mjs'",t)
    if m: return node(m.group(1))
    b=t[t.index('node:'):]
    b=b[:b.index('\n  ]')] if '\n  ]' in b else b
    out=''
    for tag,attrs in re.findall(r'\[\s*"(\w+)",\s*\{(.*?)\}\s*\]',b,re.S):
        at=re.findall(r'(\w+): "([^"]*)"',attrs)
        out+='<'+tag+''.join(f' {k}="{v}"' for k,v in at if k!='key')+'/>'
    return out
sprite='<svg width="0" height="0" style="position:absolute" aria-hidden="true">'+''.join(f'<symbol id="i-{n}" viewBox="0 0 24 24">{node(n)}</symbol>' for n in names)+'</svg>'
b64=lambda p:base64.b64encode(open(p,'rb').read()).decode()
fonts=[('IBM Plex Sans',w,'normal',P+f'@fontsource+ibm-plex-sans@5.3.0/node_modules/@fontsource/ibm-plex-sans/files/ibm-plex-sans-latin-{w}-normal.woff2') for w in (400,500,600)]
fonts+=[('IBM Plex Mono',400,'normal',P+'@fontsource+ibm-plex-mono@5.3.0/node_modules/@fontsource/ibm-plex-mono/files/ibm-plex-mono-latin-400-normal.woff2'),
('Literata Variable','200 900','normal',P+'@fontsource-variable+literata@5.3.0/node_modules/@fontsource-variable/literata/files/literata-latin-wght-normal.woff2'),
('Carlito',400,'normal','Carlito-Regular.woff2'),('Carlito',700,'normal','Carlito-Bold.woff2'),('Carlito',400,'italic','Carlito-Italic.woff2')]
ff=''.join(f"@font-face{{font-family:'{a}';font-weight:{w};font-style:{st};font-display:block;src:url(data:font/woff2;base64,{b64(p)}) format('woff2')}}\n" for a,w,st,p in fonts)
th=open('/home/user/gact-tui/web/src/theme/themes.css').read()
def block(sel):
    i=th.index(sel); j=th.index('{',i); k=th.index('\n}',j)
    b=re.sub(r'/\*.*?\*/','',th[j+1:k],flags=re.S)
    keep=[l.strip() for l in b.split('\n') if l.strip() and not re.match(r'\s*--(syntax|terminal|attention|scale|sidebar-(primary|ring)|status-(ref|sup))',l)]
    return '\n'.join(keep)
light=block(":root[data-theme='light']"); dark=block(":root[data-theme='dark']")
tokens=f":root,:root[data-theme='light'],.paper{{{light}}}\n:root[data-theme='dark']{{{dark}}}\n:root[data-theme='dark'] .paper{{{light}}}\n"
rows=[l.strip().split(',') for l in open('co2_mm_mlo.csv') if l[0] in '12']
def path(col,w,h,x0,x1,y0,y1):
    pts=[]
    for r in rows:
        v=float(r[col]); x=float(r[2])
        if v<0: continue
        pts.append(f"{(x-x0)/(x1-x0)*w:.1f} {h-(v-y0)/(y1-y0)*h:.1f}")
    return 'M'+'L'.join(pts)
ann={y:s.mean(float(r[3]) for r in rows if int(r[0])==y) for y in range(1959,2026)}
data=dict(mm=path(3,200,136,1956,2029,305,437),ds=path(4,200,136,1956,2029,305,437),mmS=path(3,380,262,1955,2029,300,440),dsS=path(4,380,262,1955,2029,300,440),rise=[round(ann[y]-ann[y-1],2) for y in range(1960,2026)])
logo=open('clio-logo.svg').read().replace('<svg ','<svg class="logo" aria-hidden="true" ',1)
logo=re.sub(r'<title>.*?</title>','',logo)
html=f"""<!doctype html>
<html lang="en" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CLIO document editor: wire demo</title>
<meta name="claude:search" content="A clickable wire demo, version 2, of a document editor inside a research assistant app: a Word report shown as formatted text in the app's own colours with a Print view over white, a slide deck and a spreadsheet, beside a conversation. Click through a selection with its full format bar, the floating toolbox at the top, the assistant writing into the document, reviewing its changes, comments and versions, in dark and light themes and at phone width. Fixed sample content about carbon dioxide at Mauna Loa, not a working editor.">
<style>
{ff}{tokens}{open('style.css').read()}</style></head><body>
{sprite}<div id="root"></div>
<script>const DATA={json.dumps(data)};const LOGO={json.dumps(logo)};
{open('app.js').read()}</script></body></html>"""
os.makedirs('../demo',exist_ok=True)
open('../demo/index.html','w').write(html);print(len(html)//1024,'KB',len(names),'icons')
