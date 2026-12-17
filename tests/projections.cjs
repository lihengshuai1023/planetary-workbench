const assert=require('node:assert/strict'),fs=require('fs'),vm=require('vm'),path=require('path');
const context={console,URL,URLSearchParams,TextDecoder,TextEncoder,setTimeout,clearTimeout};
context.self=context;context.window=context;vm.createContext(context);
for(const file of ['vendor/ol.js','vendor/proj4.js','map.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../planetary_workbench/web',file),'utf8'),context);
const R=1737400,expected=2*R*Math.tan(Math.PI/36);
assert.ok(Math.abs(context.ol.proj.get('MOON:GEO').getMetersPerUnit()-R*Math.PI/180)<1e-8);
assert.ok(Math.abs(context.ol.proj.getPointResolution('MOON:GEO',1,[0,0],'m')-R*Math.PI/180)<1e-8);
for(const [key,sign] of [['south',-1],['north',1]]){
  assert.equal(context.ol.proj.getPointResolution('MOON:'+key,1,[0,0]),1);
  const pole=context.proj4('MOON:GEO','MOON:'+key,[0,sign*90]);assert.ok(Math.hypot(...pole)<1e-7);
  const p=context.proj4('MOON:GEO','MOON:'+key,[0,sign*80]);assert.ok(Math.abs(Math.hypot(...p)-expected)<1e-6);
  assert.ok(Math.abs(context.ol.proj.getPointResolution('MOON:'+key,1,p)-(1+Math.sin(80*Math.PI/180))/2)<1e-10);
  for(let lon=-170;lon<=170;lon+=10)for(const lat of [sign*60,sign*80,sign*89.999]){
    const xy=context.proj4('MOON:GEO','MOON:'+key,[lon,lat]),back=context.proj4('MOON:'+key,'MOON:GEO',xy);
    assert.ok(Math.abs(back[0]-lon)<1e-7);assert.ok(Math.abs(back[1]-lat)<1e-7);
  }
}
console.log('Moon units, local pixel scale, polar analytic and 210 coordinate round trips passed');

const Editor=vm.runInContext('MoonMap.Editor',context);
for(const [pole,sign] of [['south',-1],['north',1]]){
  const ring=[[104.995128,sign*87.496954],[100.894012,sign*87.553049],
    [-108.404145,sign*87.252163],[-112.138243,sign*87.201602],[104.995128,sign*87.496954]];
  const footprint={type:'Polygon',pole,coordinates:[ring]},before=JSON.stringify(footprint);
  const editor=Object.create(Editor.prototype);
  editor.viewKey='global';editor.projection='MOON:GEO';
  const globalGeometry=editor.searchGeometry(footprint);
  assert.equal(globalGeometry.getType(),'MultiLineString');
  const lines=globalGeometry.getCoordinates();
  assert.ok(lines.length>1);
  for(const line of lines){
    for(let i=1;i<line.length;i++)assert.ok(Math.abs(line[i][0]-line[i-1][0])<=180);
  }
  editor.viewKey=pole==='north'?'south':'north';
  assert.equal(editor.searchGeometry(footprint),null);
  let fitted=null;
  const selector={};context.document={getElementById:id=>{assert.equal(id,'map-view');return selector;}};
  editor.setView=function(key){this.viewKey=key;this.projection='MOON:'+key;};
  editor.map={updateSize(){},getView:()=>({fit(extent){fitted=extent;}})};
  editor.fitSearch(footprint);
  assert.equal(selector.value,pole);
  assert.equal(editor.viewKey,pole);
  assert.ok(fitted.every(value=>Number.isFinite(value)&&Math.abs(value)<100000));
  const drawn=editor.searchGeometry(footprint);
  assert.equal(drawn.getType(),'Polygon');
  assert.ok(drawn.getCoordinates()[0].length>ring.length);
  assert.equal(JSON.stringify(footprint),before);
}
console.log('Seam splitting, polar great-circle sampling, hemisphere visibility, and footprint focus passed');
