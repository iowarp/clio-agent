import sys,glob,os
from PIL import Image,ImageDraw,ImageFont
out,cols,w=sys.argv[1],int(sys.argv[2]),int(sys.argv[3]);fs=sys.argv[4:]
f=ImageFont.truetype('/usr/share/fonts/truetype/crosextra/Carlito-Bold.ttf',15)
ims=[Image.open(x).convert('RGB') for x in fs];hs=[int(i.height*w/i.width) for i in ims]
rows=[range(i,min(i+cols,len(ims))) for i in range(0,len(ims),cols)]
H=sum(max(hs[i] for i in r)+34 for r in rows)+12
S=Image.new('RGB',(cols*(w+12)+12,H),'#5b5b62');d=ImageDraw.Draw(S);y=12
for r in rows:
  for k,i in enumerate(r):
    x=12+k*(w+12);d.text((x,y),os.path.basename(fs[i])[:-4],fill='white',font=f);S.paste(ims[i].resize((w,hs[i]),Image.LANCZOS),(x,y+20))
  y+=max(hs[i] for i in r)+34
S.save(out,quality=88)
