"use strict";
// Exercise the actual OpenLayers transformations, independently of the desktop renderer.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const scope=vm.createContext({console,URL,Blob,atob,performance,setTimeout,TextEncoder,TextDecoder});
for(const file of ["vendor/proj4","vendor/ol","map"]){
  vm.runInContext(fs.readFileSync("planetary_workbench/web/"+file+".js","utf8"),scope);
}
const MoonMap=vm.runInContext("MoonMap",scope);
const editor=Object.create(MoonMap.Editor.prototype);
for(const key of ["layer","catalogLayer","previewLayer","searchLayer"]){
  editor[key]=new scope.ol.layer.Vector({visible:true});
}
const shape={type:"Polygon",coordinates:[[[179,15],[-179,15],[-179,13],[179,13],[179,15]]]};
editor.region={kind:"rectangle",bounds:{west:170,east:-170,south:10,north:30}};
editor.searchCenters=[{scene:"scene",xy:[180,15]}];
editor.searchProducts=[{metadata:{footprint:shape}}];
editor.products=[{selected:true,metadata:{footprint:shape}},{selected:false,metadata:{footprint:shape}}];
editor.previewFootprint=shape;
let data=editor.globeLayers();
assert.equal(data.bounds.west,170);
assert.equal(data.bounds.east,-170);
assert.equal(data.markers.length,1);
assert.equal(data.markers[0].id,"scene");
assert.equal(data.outlines.length,3);
assert.equal(new Set(data.outlines.map(x=>x.color)).size,3);
editor.searchLayer.setVisible(false);
editor.catalogLayer.setVisible(false);
editor.previewLayer.setVisible(false);
editor.region={kind:"polar_rectangle",pole:"south",extent:[-50000,-20000,50000,20000]};
data=editor.globeLayers();
assert.equal(data.bounds,null);
assert.equal(data.markers.length,0);
assert.equal(data.outlines.length,1);
assert.equal(data.outlines[0].geometry.type,"MultiLineString");
for(const line of data.outlines[0].geometry.coordinates){
  assert(line.length>=2&&line.every(([x,y])=>x>=-180&&x<=180&&y>=-90&&y< -85));
}
const hole=[[3,3],[4,3],[3,4]];
editor.region={kind:"polygon",vertices:[[0,0],[15,0],[0,15]],holes:[hole]};
data=editor.globeLayers();
assert.equal(data.outlines[0].geometry.coordinates.length,2);
assert.equal(data.outlines[0].geometry.coordinates[1].length,4);
assert.equal(hole.length,3,"Rendering must not mutate task vertices");
editor.layer.setVisible(false);
assert.equal(editor.globeLayers().outlines.length,0);
console.log("Moon region, polar, crossing and footprint layer checks passed");
