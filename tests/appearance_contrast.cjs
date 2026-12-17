// Check the actual CSS palette without downloading a reference palette or UI tooling.
const assert=require("node:assert/strict");
const fs=require("node:fs");
const css=fs.readFileSync("planetary_workbench/web/style.css","utf8");
function luminance(hex){
  const rgb=hex.slice(1).replace(/^(.)(.)(.)$/,"$1$1$2$2$3$3").match(/../g)
    .map(s=>parseInt(s,16)/255).map(v=>v<=0.04045?v/12.92:((v+.055)/1.055)**2.4);
  return rgb[0]*.2126+rgb[1]*.7152+rgb[2]*.0722;
}
function check(mode,source){
  const root=source.match(/:root\s*\{([^}]+)\}/)[1];
  const colors=Object.fromEntries([...root.matchAll(/--([\w-]+):\s*(#\w+)/g)].map(([,k,v])=>[k,v]));
  let lowest=Infinity,total=0;
  function pair(key,base){
    const a=luminance(key==="white"?"#fff":colors[key]),b=luminance(colors[base]);
    const ratio=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
    assert.ok(ratio>=4.5,mode+" "+key+" / "+base+" "+ratio);
    lowest=Math.min(ratio,lowest);
    total++;
  }
  for(const key of ["ink","dim","accent","success","danger","caution"]){
    for(const base of ["surface","field","tone","selected","hover","rail","canvas"])pair(key,base);
  }
  for(const key of ["success","danger","caution"])pair(key,key+"-bg");
  for(const base of ["primary","primary-hover"])pair("white",base);
  console.log(mode,total,"text pairs passed, minimum contrast",lowest.toFixed(2));
}
const [light,dark]=css.split(/@media\s*\(prefers-color-scheme:\s*dark\)/);
check("light",light);
check("dark",dark);
