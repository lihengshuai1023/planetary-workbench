"use strict";
// No renderer or external terrain required. Check clipping, motion and
// cancellation with an outstanding reader that never returns stale meshes.
const assert=require("node:assert/strict");
global.window={};
global.ResizeObserver=class { observe(){} disconnect(){} };
require("../planetary_workbench/web/result_terrain.js");
const {centreWindow,install}=window.resultTerrain;
const grid={extent:[-4000,-3000,4000,3000],resolution_m:2};
assert.deepEqual(centreWindow(grid,grid.extent),[-1024,-1024,1024,1024]);
assert.deepEqual(centreWindow(grid,[-5000,101,11,113]),[-3018,100,-970,114]);
assert.deepEqual(centreWindow(grid,[0,0,4,4]),[0,0,4,4]);
assert.equal(centreWindow(grid,[0,0,4,1]),null);
assert.equal(centreWindow(grid,[4000,0,6000,200]),null);
const nodes={};
const el=k=>nodes[k]??=( {hidden:true,removeAttribute(n){delete this[n];},
  setAttribute(n,v){this[n]=v;},getAttribute(n){return this[n];},classList:{contains:()=>false}});
let extent=[0,0,100,100],next=0;
const view={calculateExtent:()=>extent};
const session={seq:0,grid,layer:{type:"elevation"},map:{getSize:()=>[100,100],getView:()=>view}};
const pending=new Map(),requests=[];
global.setTimeout=fn=>{pending.set(++next,fn);return next;};
global.clearTimeout=k=>pending.delete(k);
const flush=()=>{for(const fn of pending.values())fn();pending.clear();};
const viewer=install(session,{el,valid:()=>true,notify(){},sidebar(){},base:()=>({}),
  press:(e,b)=>e.setAttribute("aria-pressed",String(b)),call:(s,id,data,book,signal)=>{
    requests.push({data,id,signal});return new Promise(()=>{});
  }});
el("terrain").onclick();
el("follow-mesh").checked=true;el("follow-mesh").onchange();
assert.equal(requests[0].id,"mesh");
viewer.moved();flush();
assert.equal(requests.length,1);
extent=[0,0,100,150];viewer.moved();
assert.equal(requests[0].signal.aborted,true);
extent=[0,0,100,200];viewer.moved();
flush();
assert.equal(requests.length,2);
assert.deepEqual(requests[1].data.bounds.map(Math.round),extent);
extent=[0,0,100,350];viewer.moved();
viewer.reset();flush();
assert.equal(requests[1].signal.aborted,true);
assert.equal(requests.length,2);
assert.equal(el("follow-mesh").checked,false);
