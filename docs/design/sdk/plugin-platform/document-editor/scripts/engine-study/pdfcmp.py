import fitz,sys
L=[l.split() for l in open(sys.argv[1])]
for a,b in zip(L[::2],L[1::2]):
    x,y=fitz.open(a[-1]),fitz.open(b[-1]); r=[]
    for i in range(min(len(x),len(y))):
        p,q=x[i].get_pixmap(dpi=40),y[i].get_pixmap(dpi=40)
        d=sum(abs(u-v)>24 for u,v in zip(p.samples,q.samples))/len(p.samples) if len(p.samples)==len(q.samples) else 1
        if d>0: r.append((i+1,round(d*100,2)))
    print(a[0],'pages',len(x),len(y),'pages with different pixels (page,%)',r)
