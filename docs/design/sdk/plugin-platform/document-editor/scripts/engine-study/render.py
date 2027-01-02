import json,subprocess,sys,os,glob
H='/home/user/clio-agent/tools/document-helper/dist'
pack=json.load(open(H+'/fonts/pack.json')); print(str(pack)[:300],file=sys.stderr)
ents=pack['files'] if isinstance(pack,dict) else pack
fonts=[{'family':e['family'],'path':H+'/fonts/'+(e.get('file') or e.get('path')),'bold':bool(e.get('bold')),'italic':bool(e.get('italic'))} for e in ents]
out=os.path.abspath(sys.argv[1])
for s in sys.argv[2:]:
    d=out+'/'+os.path.basename(s).replace('.','_'); os.makedirs(d,exist_ok=True)
    for f in glob.glob(d+'/*'): os.remove(f)
    r=subprocess.run(['node',H+'/document-helper.mjs'],input=json.dumps({'action':'convert','target':'pdf','paper':'letter','source':s,'output_dir':d,'now':'2027-01-02T00:00:00Z','fonts':fonts}),capture_output=True,text=True)
    j=json.loads(r.stdout); print(os.path.basename(s),j.get('ok'),j.get('pages'),j.get('reason'),(j.get('output') or j.get('message')))
