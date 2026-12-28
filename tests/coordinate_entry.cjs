"use strict";
// Coordinate handlers against small inputs and the real lunar projection helpers.
const assert=require("node:assert/strict"),test=require("node:test"),fs=require("node:fs"),vm=require("node:vm");
const path=require("node:path"),source=name=>fs.readFileSync(path.join(__dirname,"../planetary_workbench/web",name),"utf8");
const app=source("app.js");
class Field{
  constructor(tag){
    this.tag=tag;this.dataset={};this.validity={valid:true};this.attrs={};this.events={};this.children=[];
    this.value="";this.title="";this.textContent="";this.classList={toggle(){}};
  }
  setAttribute(k,v){this.attrs[k]=v;}
  hasAttribute(k){return k in this.attrs;}
  removeAttribute(k){delete this.attrs[k];}
  setCustomValidity(msg){this.validity.valid=!msg;this.validationMessage=msg;}
  addEventListener(k,fn){(this.events[k]??=[]).push(fn);}
  emit(k,props={}){for(const fn of this.events[k]||[])fn({target:this,currentTarget:this,...props});}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  querySelector(s){if(s==="input:invalid")return this.children.flatMap(c=>c.children).find(e=>!e.validity.valid);}
}
function setup(region){
  const nodes={},$=id=>nodes[id]??=new Field(id);
  const c={console,URL,URLSearchParams,TextDecoder,TextEncoder,setTimeout,clearTimeout,$,
    editor:null,regionDraft:structuredClone(region),degreeEntry:false,regionPart:0,regionRing:0,editCount:0,
    node:tag=>new Field(tag),clone:structuredClone,edited(){},document:new Field("document")};
  c.self=c.window=c;vm.createContext(c);
  const run=code=>vm.runInContext(code,c);
  for(const file of ["vendor/ol.js","vendor/proj4.js","map.js"])run(source(file));
  const segment=(start,end)=>app.slice(app.indexOf(start),app.indexOf(end,app.indexOf(start)));
  run(segment("const coordKeys=","const defaultBounds=")+segment("function taskFieldValue(","const taskGraphemes=")+
    segment("function polarCornerFields","function renderRegionFields")+
    segment("function coordinateUnderflow(","async function saveTask(")+segment("function activePart(","$(\"region-rectangle\").addEventListener"));
  $("has-region").checked=true;
  c.renderRegionFields=()=>run('renderVertices();if(regionDraft.extent)polarKeys.forEach((key,i)=>$(key).value=polarCornerFields(regionDraft)[i]);');
  c.setRegion=(value,record,refresh=c.renderRegionFields)=>{c.regionDraft=value;refresh();};
  c.renderRegionFields();
  return {$,c,run,read:()=>JSON.parse(run("JSON.stringify(readRegion())"))};
}
const extent=[-1526.879565,-485.284686,1713.8273,53.456765];
test("Esc 恢复失焦前输入的合法坐标，输入法取消不触发，失焦后不产生编辑历史",()=>{
  for(const [region,input] of [
    [{kind:"rectangle",bounds:{west:0,east:15,south:1,north:10}},$=>$("west")],
    [{kind:"polar_rectangle",pole:"south",extent},$=>$("polar-x0")],
    [{kind:"polygon",vertices:[[0,0],[0,20],[20,0]]},$=>$("vertices").children[0].children[1]]
  ]){
    const {$,c,read}=setup(region);
    for(const [k,v] of Object.entries(region.bounds||{}))$(k).value=v;
    let handled=false;
    const event={key:"Escape",preventDefault(){handled=true;}},field=input($);
    c.setRegion=()=>assert.fail("恢复原值无需新增编辑记录");
    field.value="3";field.emit("input");field.emit("keydown",{...event,isComposing:true});
    assert(!handled);assert.equal(field.value,"3");
    field.emit("keydown",event);assert(handled);field.emit("change");
    assert.deepEqual(read(),region);
  }
});
test("米制数值复制不截断，切换单位和修改一侧不改变其他三界",()=>{
  const {$,read}=setup({kind:"polar_rectangle",pole:"south",extent});
  assert.equal($("polar-x0").valueAsNumber,extent[0]);
  $("region-degrees").emit("click");assert.deepEqual(read().extent,extent);
  $("region-metres").emit("click");$("polar-x1").value="1.700123456e3";
  assert.deepEqual(read().extent,[extent[0],extent[1],1700.123456,extent[3]]);
});
test("极点经度未定义，改纬度后可正常编辑",()=>{
  const {$,read}=setup({kind:"polar_rectangle",pole:"north",extent:[0,0,2000,2500]});
  $("region-degrees").emit("click");$("polar-x0").value="31";
  assert.throws(read,/极点/);
  $("polar-y0").value="89.99";
  assert.ok(read().extent[0]>0);
});
test("两个对角都在半球内也须核对另两个投影角点",()=>{
  const {$,read}=setup({kind:"polar_rectangle",pole:"south",extent});
  $("polar-x0").value="-3000000";$("polar-y1").value="3000000";
  assert.throws(read,/半球/);
});
test("超过半球的米制顶点不改变草稿，切换单位后告知恢复",()=>{
  const vertices=[[-1000,-1000],[1500,-1200],[700,1600],[-1800,900]];
  const {$,read,c}=setup({kind:"polar_polygon",pole:"north",parts:[{vertices,holes:[]}]});
  const x=$("vertices").children[0].children[1];
  x.value="-3474801";x.emit("change");
  assert.throws(read,/半球/);
  $("region-degrees").emit("click");
  assert.match($("validation").textContent,/上一次/);assert.deepEqual(read().parts[0].vertices,vertices);
  assert.equal(c.degreeEntry,true);
});
test("在 WebKit 把下溢重排为 0 前拦截，保留合法零值和科学计数",()=>{
  const {$,read}=setup({kind:"rectangle",bounds:{west:-5,east:25,south:1,north:3}});
  for(const [id,n] of Object.entries({east:25,south:1,north:3}))$(id).value=String(n);
  for(const id of ["west","rect-west","polar-x0"]){
    const field=$(id);field.value="-1e-600";field.emit("input");
    assert.equal(field.value,"");
  }
  assert.throws(read,/坐标/);
  for(const [raw,num] of [["0",0],["-0e-500",-0],["-.205e2",-20.5]]){
    $("west").value=raw;$("west").emit("input");
    assert.equal(read().bounds.west,num||0);
  }
});
