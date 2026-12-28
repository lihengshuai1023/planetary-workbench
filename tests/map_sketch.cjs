"use strict";
// Real OpenLayers Draw and application handlers with an in-memory map and no renderer.
const test=require("node:test"),assert=require("node:assert/strict");
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path");
const source=file=>fs.readFileSync(path.join(__dirname,"../planetary_workbench/web",file+".js"),"utf8");
const app=source("app"),segment=(start,end)=>{
  const a=app.indexOf(start),b=app.indexOf(end,a);
  assert(a>=0&&b>a,start);
  return app.slice(a,b);
};
const raw=vm.createContext({console,setTimeout,clearTimeout,URL,URLSearchParams,TextDecoder,TextEncoder});
raw.window=raw.self=raw;
for(const file of ["vendor/ol","vendor/proj4","map"])vm.runInContext(source(file),raw);
const Editor=vm.runInContext("MoonMap.Editor",raw),{ol}=raw;
ol.proj.disableCoordinateWarning();
function setup(mode="polygon"){
  const nodes={},$=id=>nodes[id]??={value:id==="name"?"任务":"",addEventListener(k,fn){this[k]=fn;},querySelector(){}};
  const original={kind:"rectangle",bounds:{west:-12,east:35,north:25,south:-5}};
  const errors=[],writes=[];
  const c=vm.createContext({$,dirty:false,saving:false,selectionPending:false,clone:structuredClone,
    undo:[null],redo:[],current:{id:"a",revision:2,region:original},regionDraft:original,referenceDemDraft:null,
    edited(){},editCount:1,readRegion:()=>c.regionDraft,setRegion:r=>{c.regionDraft=r;},
    status:m=>$("status").textContent=m,confirm:()=>false,cancelTaskOpen(){},fail:e=>{throw e;},
    api:(url,method,data)=>writes.push(data),workbenchView:{modeHint(){},studyActions(){}}});
  c.window=c;
  const editor=c.editor=Object.assign(Object.create(Editor.prototype),{
    projection:"MOON:GEO",viewKey:"global",map:{
      addInteraction(i){i.getMap=()=>this;},removeInteraction(){},isRendered:()=>false,
      getView:()=>({getProjection:()=>ol.proj.get(editor.projection)}),getPixelFromCoordinate:p=>p.map(x=>100*x)
    },
    onChange(r){c.undo.push(c.regionDraft);c.redo=[];c.regionDraft=r;c.updateHistoryButtons();},
    onError:e=>errors.push(e.message)
  });
  vm.runInContext(segment("function hasDraft()","async function readJsonFile(")+
    segment("function updateHistoryButtons(","function renderReferenceDem(")+
    segment("function invalidVertex()","function readRegion()")+
    segment("async function saveTask()","function currentSearchRegion()")+
    segment('$("undo").addEventListener','for(const key of ["name","goal","notes"])')+
    segment('$("map-view").addEventListener','$("fit-region").addEventListener')+
    segment("editor.onSketch=",'for(const [key,label] of [["in","放大地图"]'),c);
  editor.setMode(mode);
  const point=(x,y)=>{
    for(const type of ["pointermove","pointerdown","pointerup"]){
      const e=new ol.MapBrowserEvent(type,editor.map,{type,pointerType:"mouse",button:0},false,undefined,[]);
      e.pixel=editor.map.getPixelFromCoordinate([x,y]);e.coordinate=[x,y];
      editor.draw.handleEvent(e);
    }
  };
  return {c,editor,point,$,errors,writes,original};
}
test("未闭合时保存、检索、导出、切任务、误换投影均不误用或覆盖原范围",async()=>{
  const {point,c,editor,original,writes,$}=setup();
  point(0,0);point(5,0);point(5,5);
  assert(c.hasDraft());assert(!c.canLeave());assert(!c.canDiscardDrawing());
  assert.equal(await c.saveTask(),false);
  assert.equal(writes.length,0);assert.match($("status").textContent,/Esc/);
  for(const id of ["map-view","search-current-region","export-region","import-region","has-region","fit-region"]){
    let stopped=false;
    const event={preventDefault(){},stopImmediatePropagation(){stopped=true;}};
    if(id==="map-view"){$(id).value="north";$(id).change(event);assert.equal($(id).value,"global");}
    else $(id).click(event);
    assert(stopped,id);
  }
  assert(editor.sketching);assert.equal(c.regionDraft,original);
  c.confirm=()=>true;assert(c.canDiscardDrawing());assert(!c.hasDraft());assert.equal(c.regionDraft,original);
});
test("绘制中撤回一点，完成后再撤整区。未点完的下一次绘制不混入重做记录",()=>{
  const {point,c,editor,original,$}=setup();
  point(0,0);point(5,0);point(5,5);$("undo").click();
  assert.equal(c.regionDraft,original);assert.equal(c.undo.length,1);assert(editor.sketching);
  point(4,6);point(4,6);
  assert(!editor.sketching);assert.deepEqual(structuredClone(c.regionDraft.vertices),[[0,0],[5,0],[4,6]]);
  $("undo").click();assert.equal(c.regionDraft,original);
  point(5,0);assert($("redo").disabled);$("undo").click();
  assert(!editor.sketching);assert(!$("redo").disabled);assert.equal(c.redo.length,1);
  $("redo").click();assert.equal(c.regionDraft.kind,"polygon");
});
test("新画矩形首点可撤回。切换工具后，旧绘制事件不再替换研究区",()=>{
  const {c,point,editor,original,$}=setup("rectangle");
  c.undo=[];point(-12,-10);assert(!$("undo").disabled);$("undo").click();
  assert($("undo").disabled);assert(!editor.sketching);
  point(1,1);const stale=editor.draw;editor.setMode("polygon");point(2,3);
  stale.dispatchEvent({type:"drawend",feature:new ol.Feature(ol.geom.Polygon.fromExtent([1,1,2,2]))});
  assert.equal(c.regionDraft,original);assert(editor.sketching);
  editor.setMode("pan");assert(!c.hasDraft());
});
test("退化矩形、经纬网外点、隐藏的半球外角均保留原区。合法跨缝仍可绘制",()=>{
  const {c,point,editor,original,errors}=setup("rectangle");
  point(-12,1);point(-12,4);point(0,0);point(10,94);point(-189,5);point(5,0);
  editor.viewKey="south";editor.projection="MOON:south";
  point(3000000,0);point(0,3000000);
  assert.equal(errors.length,4);assert.equal(c.regionDraft,original);assert.equal(c.undo.length,1);
  editor.viewKey="seam";editor.projection="MOON:GEO";point(178,-1);point(182,2);
  assert.deepEqual(structuredClone(c.regionDraft.bounds),{west:178,east:-178,south:-1,north:2});
  point(0,78);point(360,85);
  assert.deepEqual(structuredClone(c.regionDraft.bounds),{west:-180,east:180,south:78,north:85});
});
test("拖动到经纬网外还原地图，撤销替换图形后抬手不能再提交旧拖动",()=>{
  const {editor,c,errors,original}=setup();
  editor.region=original;editor.source=new ol.source.Vector({wrapX:false});editor.setMode("edit");
  const release=feature=>editor.modify.dispatchEvent({type:"modifyend",features:new ol.Collection([feature])});
  const f=editor.source.getFeatures()[0];
  f.getGeometry().setCoordinates([[[-181,2],[8,2],[8,5],[0,5],[-181,2]]]);
  release(f);assert.equal(errors.length,1);
  assert.deepEqual(Array.from(editor.source.getExtent()),[-12,-5,35,25]);
  const old=editor.source.getFeatures()[0];
  editor.setRegion({kind:"rectangle",bounds:{west:0,east:8,south:2,north:4}});
  release(old);assert.equal(c.regionDraft,original);
  release(editor.source.getFeatures()[0]);assert.equal(c.regionDraft.kind,"polygon");
});
test("调整极区矩形期间替换边界，不可用旧对角改写新范围，下次拖动保持可用",()=>{
  const {editor,c,original}=setup();
  editor.source=new ol.source.Vector({wrapX:false});editor.layer={getStyle:()=>new ol.style.Style()};
  editor.viewKey="south";editor.projection="MOON:south";
  const box=extent=>({kind:"polar_rectangle",pole:"south",extent});
  editor.region=box([-5000,-5000,5000,5000]);editor.setMode("edit");
  const pointer=(type,coordinate)=>editor.modify.handleEvent({
    type,coordinate,pixel:editor.map.getPixelFromCoordinate(coordinate),activePointers:type==="pointerup"?[]:[{}],
    originalEvent:{pointerId:1,button:0,isPrimary:true,preventDefault(){}}
  });
  pointer("pointerdown",[-5000,-5000]);pointer("pointerdrag",[-7000,-8000]);
  assert.deepEqual(Array.from(editor.source.getExtent()),[-7000,-8000,5000,5000]);
  const revised=box([-300,-500,900,100]);editor.setRegion(revised);
  pointer("pointerdrag",[-9000,-9000]);pointer("pointerup",[-9000,-9000]);
  assert.equal(c.regionDraft,original);assert.deepEqual(Array.from(editor.source.getExtent()),revised.extent);
  pointer("pointerdown",[-300,-500]);pointer("pointerdrag",[-800,-900]);pointer("pointerup",[-800,-900]);
  assert.deepEqual(Array.from(c.regionDraft.extent),[-800,-900,900,100]);
});
