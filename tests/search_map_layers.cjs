// Use the bundled projections and OpenLayers objects, without launching a desktop or fetching imagery.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const live=new Set();
class TestURL extends URL{
  static createObjectURL(blob){
    const url=super.createObjectURL(blob);
    live.add(url);
    return url;
  }
  static revokeObjectURL(url){
    assert(live.delete(url));
    super.revokeObjectURL(url);
  }
}
const scope=vm.createContext({console,URL:TestURL,Blob,atob,performance,setTimeout,TextEncoder,TextDecoder});
for(const path of ["vendor/proj4","vendor/ol","map"])
  vm.runInContext(fs.readFileSync("planetary_workbench/web/"+path+".js","utf8"),scope);
const ol=scope.ol,map=vm.runInContext("MoonMap",scope);
const selector={};
scope.document={getElementById:()=>selector};
const editor=Object.create(map.Editor.prototype);
editor.analysisGroup=new ol.layer.Group({layers:[]});
editor.map={getSize:()=>[900,520],getView:()=>editor.view,setView(v){editor.view=v;v.setViewportSize(this.getSize());},updateSize(){}};
for(const method of ["renderGrid","setCatalog","setSearch","renderRegion"])editor[method]=()=>{};
const layers=()=>editor.analysisGroup.getLayers().getArray();
const png="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAJUbwZsAAAAASUVORK5CYII=";
function grid(lat,lon,half){
  return {key:lat+"/"+lon+"/"+half,extent:[-half,-half,half,half],
    proj:`+proj=laea +lat_0=${lat} +lon_0=${lon} +R=1737400 +units=m +x_0=0 +y_0=0 +no_defs`};
}
for(const [lat,pole,opposite] of [[-90,"south","north"],[90,"north","south"]]){
  editor.setView("global");
  const view=editor.view,center=view.getCenter(),resolution=view.getResolution();
  editor.setAnalysis(grid(lat,0,302850),{valid:png,preview:png});
  editor.setAnalysisStyle(["valid"],.57);
  assert.equal(editor.view,view);
  assert.deepEqual(view.getCenter(),center);
  assert.equal(view.getResolution(),resolution);
  assert.equal(live.size,2);
  editor.setView(opposite);
  assert.equal(layers().length,0);
  assert(!editor.analysisGroup.getVisible());
  editor.fitAnalysis();
  assert.equal(selector.value,pole);
  assert.equal(editor.analysisGroup.getOpacity(),.57);
  const [preview,mask]=layers();
  assert.equal(preview.get("analysisKey"),"preview");
  assert(!preview.getVisible()&&mask.getVisible());
  const proj=mask.getSource().getProjection();
  assert(Math.hypot(...ol.proj.transform([0,0],proj,editor.projection))<1e-5);
  assert(ol.extent.containsCoordinate(mask.getExtent(),[0,0]));
  editor.setView("seam");
  assert.equal(mask.getSource(),null);
  const e=layers()[1].getExtent();
  assert.equal(e[0],0);
  assert.equal(e[2],360);
  assert.equal(e[lat>0?3:1],lat);
  assert.equal(live.size,2);
}
editor.setAnalysis(grid(0,180,30000),{common:png});
assert.equal(live.size,1);
assert.equal(layers().length,1);
assert(ol.extent.containsCoordinate(layers()[0].getExtent(),[180,0]));
editor.setView("global");
assert.equal(layers().length,2);
for(const layer of layers())assert(ol.extent.getWidth(layer.getExtent())<3);
editor.fitAnalysis();
assert.equal(selector.value,"seam");
editor.setAnalysis(null);
assert.equal(layers().length,0);
assert.equal(live.size,0);
assert.throws(()=>editor.setAnalysis(grid(70,10,5000),{valid:png,common:"!!!"}));
assert.equal(live.size,0);
console.log("Online analysis layer ordering, projection, view persistence and disposal passed");

// Exercise the actual OpenLayers canvas source, without a browser or any remote imagery.
const ctx={
  rect(){},clip(){},beginPath(){},stroke(){},lineTo(){},moveTo(){this.lines++;},
  setLineDash(value){this.dash=value;},
  createImageData(w,h){return {data:new Uint8ClampedArray(w*h*4)};},
  putImageData(image){this.pixels=image.data;}
};
scope.document.createElement=tag=>{
  assert.equal(tag,"canvas");
  return {getContext:()=>ctx};
};
delete editor.setSearch;
editor.searchSource=new ol.source.Vector({wrapX:false});
editor.searchImage=new ol.layer.Image();
editor.setView("global");
function draw(extent,resolution){
  ctx.lines=0;ctx.pixels=null;
  return editor.searchImage.getSource().getImage(extent,resolution,1,ol.proj.get(editor.projection)).getImage();
}
const rgba=(x,y,w=100)=>Array.from(ctx.pixels.slice((x+y*w)*4,(x+y*w+1)*4));
const ring=(x,y,u,v)=>[[x,y],[x,v],[u,v],[u,y],[x,y]];
const item=(rings,pole)=>({selected:true,metadata:{footprint:{type:"Polygon",coordinates:rings,pole}}});
const blank=[0,0,0,0];
const copies=Array(200).fill(item([ring(-4,-4,1,4),ring(-3,-3,0,3)]));
editor.setSearch(copies);
assert.equal(editor.searchSource.getFeatures().length,200);
assert.equal(editor.searchImage.getSource(),null);
editor.setSearch([...copies,item([ring(3,1.01,4,1.02)])]);
assert.equal(editor.searchSource.getFeatures().length,0);
assert.equal(editor.searchDistribution.shapes.length,201);
draw([-5,-5,5,5],.1);
assert.equal(editor.searchDistribution.detail,false);
assert.deepEqual(rgba(15,50),[243,66,116,214]); // 200 overlaid scenes
assert.deepEqual(rgba(30,50),blank); // interior hole
assert.deepEqual(rgba(84,39),[28,224,229,154]); // scene 201, thinner than one screen pixel
draw([2.5,.5,4.5,2.5],.02);
assert.equal(editor.searchDistribution.detail,true);
assert.equal(ctx.lines,1); // the 200 offscreen footprints were not drawn
const estimated=item([ring(3,1.01,4,1.02)]);
estimated.metadata.footprint_estimated=true;
editor.setSearch([estimated]);
assert.equal(editor.estimatedCount,1);
assert(editor.searchSource.getFeatures()[0].getStyle().getStroke().getLineDash().length);
editor.setSearch([...copies,estimated]);
draw([2.5,.5,4.5,2.5],.02);
assert.equal(ctx.lines,1);
assert.equal(ctx.strokeStyle,map.estimateColor);
assert(ctx.dash.length);
editor.setSearch(Array(201).fill(item([ring(178,-2,-178,2)])));
draw([-180,-90,180,90],1);
assert.deepEqual(rgba(180,90,360),blank);
assert(rgba(0,90,360)[3]&&rgba(359,90,360)[3]);
editor.fitChecked();
assert.equal(editor.viewKey,"seam");
assert(ol.extent.getWidth(editor.searchDistribution.extent)<5);
const poleRing=[[-135,-85],[-45,-85],[45,-85],[135,-85],[-135,-85]];
editor.setSearch(Array(201).fill(item([poleRing],"south")));
draw([0,-90,360,90],1);
assert(rgba(30,179,360)[3]&&rgba(330,179,360)[3]);
assert.deepEqual(rgba(180,170,360),blank);
editor.setView("north");
assert.equal(editor.searchImage.getSource(),null);
editor.fitChecked();
assert.equal(editor.viewKey,"south");
draw([-300000,-300000,300000,300000],6000);
assert(rgba(50,50)[3]);
editor.setSearch([]);
assert.equal(editor.searchImage.getSource(),null);
assert.equal(editor.searchDistribution,null);
assert.equal(editor.estimatedCount,0);
// An off-scene catalog center cannot shrink the real footprints in either rendering mode.
for(const size of [200,201]){
  const centers=[{scene:"M0",xy:[85,18]}];
  editor.setSearch(Array(size).fill(item([ring(178,-2,-178,2)])),centers);
  editor.fitChecked();
  assert.equal(editor.viewKey,"seam");
  assert(ol.extent.getWidth(editor.view.calculateExtent())<12);
  editor.fitCenters();
  assert.equal(editor.viewKey,"global");
  assert(ol.extent.containsCoordinate(editor.view.calculateExtent(),centers[0].xy));
}
const centers=Array.from({length:500},(_,i)=>({scene:"M"+i,xy:[i%50,-85]}));
editor.setSearch([],centers);
editor.fitChecked();
assert.equal(editor.viewKey,"south");
assert.equal(editor.searchSource.getFeatures().length,1);
assert.equal(editor.searchSource.getFeatures()[0].getGeometry().getCoordinates().length,500);
editor.setSearch([]);
assert.throws(()=>editor.fitCenters());
// An official bounding box can move the camera without generating an outline.
editor.fitSearchBounds({west:178,east:-179,south:-1,north:1});
assert.equal(editor.viewKey,'seam');
assert(ol.extent.containsExtent(editor.view.calculateExtent(),[178,-1,181,1]));
assert(ol.extent.getWidth(editor.view.calculateExtent())<10);
editor.fitSearchBounds({west:-180,east:180,south:-90,north:-87});
assert.equal(editor.viewKey,'south');
for(const lon of [-180,-90,0,90])assert(ol.extent.containsCoordinate(editor.view.calculateExtent(),editor.fromGeo([lon,-87])));
assert(!editor.searchSource.getFeatures().length);
assert(!editor.searchImage.getSource());
assert.throws(()=>editor.fitSearchBounds({west:null,east:179,south:-1,north:1}));
console.log("Batched footprint heat, details, holes, thin scenes, seam, polar fit and cleanup passed");

// Both endpoints lie on the same side of the prime meridian. A seam transform
// on the endpoints alone would silently select the complement of this sector.
delete editor.renderRegion;
editor.source=new ol.source.Vector({wrapX:false});
for(const [pole,sign] of [["south",-1],["north",1]]){
  const lat=sign*80;
  const south=sign<0?-90:75,north=sign<0?-75:90;
  for(const [west,east] of [[-32,-87],[88,40]]){
    editor.region={kind:"rectangle",bounds:{west,east,south,north}};
    for(const view of ["global","seam",pole]){
      editor.setView(view);
      for(const lon of [-160,-55,0,65,130]){
        const inside=editor.source.getFeaturesAtCoordinate(editor.fromGeo([lon,lat])).length>0;
        assert.equal(inside,lon>west||lon<east,[west,east,pole,view,lon].join(" "));
      }
    }
  }
  const info=grid(90*sign,0,300000);
  const mesh=map.partitionGrid(info,[{id:"R1C1",extent:[-300000,0,0,300000]},
    {id:"R1C2",extent:[0,0,300000,300000]}]);
  assert.equal(mesh.view,pole);
  const blocks=new ol.source.Vector({features:mesh.features,wrapX:false});
  assert.equal(blocks.getFeaturesAtCoordinate([100000,120000])[0].getId(),"R1C2");
  assert.equal(blocks.getFeaturesAtCoordinate([-100000,120000])[0].getId(),"R1C1");
}
const seamGrid=grid(0,180,30000);
const seam=map.partitionGrid(seamGrid,[{id:"R1C1",extent:seamGrid.extent}]);
assert.equal(seam.view,"seam");
assert(ol.extent.getWidth(seam.features[0].getGeometry().getExtent())<3);
console.log("Wide polar rectangles and projected analysis tiles passed");
