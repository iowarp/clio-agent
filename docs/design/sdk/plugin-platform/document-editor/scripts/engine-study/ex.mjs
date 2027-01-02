for(const m of ['ooxml-ui/docx','ooxml-ui/xlsx']){const x=await import(m);console.log(m,Object.keys(x).length,Object.keys(x).join(' ').slice(0,5000));}
