import sys,zipfile,collections
import xml.etree.ElementTree as ET
def norm(v):
    try: return repr(float(v))
    except: return {'true':'1','false':'0'}.get(v,v)
def bag(x):
    c=collections.Counter()
    for e in ET.fromstring(x).iter():
        t=e.tag.split('}')[-1]; c['<'+t+'>']+=1
        for k,v in e.attrib.items(): c[t+'@'+k.split('}')[-1]+'='+norm(v)[:50]]+=1
        if e.text and e.text.strip(): c[t+' text='+norm(e.text.strip())[:50]]+=1
    return c
a,b=zipfile.ZipFile(sys.argv[1]),zipfile.ZipFile(sys.argv[2])
for n in a.namelist():
    if n not in b.namelist(): print('DROPPED',n); continue
    x,y=a.read(n),b.read(n)
    if x==y or not n.endswith(('.xml','.rels')): continue
    p,q=bag(x),bag(y); l,g=p-q,q-p
    print(n,'| lost',sum(l.values()),dict(l.most_common(14)),'| gained',sum(g.values()),dict(g.most_common(10)))
