// Offline DOM controls only. No run or image access.
"use strict";
const fs=require("node:fs"),vm=require("node:vm"),path=require("node:path"),assert=require("node:assert/strict");
const source=file=>fs.readFileSync(path.join(__dirname,"../planetary_workbench/web/"+file+".js"),"utf8");
const extract=(file,name)=>source(file).match(new RegExp("^  function "+name+"\\([^\\n]*?\\{[\\s\\S]*?^  \\}","m"))[0];
const node=(tag,textContent="",className="")=>({
  tag,textContent,className,value:"",children:[],isConnected:true,style:{},
  append(...parts){this.children.push(...parts);},
  replaceChildren(...parts){this.children=parts;},
  setAttribute(k,v){this[k]=v;},reportValidity:()=>true,scrollIntoView(){},
  click(){if(!this.disabled)return this.onclick();}
});
const find=(parent,label)=>parent.children.find(c=>c.textContent===label);
const btn=(label,onclick)=>Object.assign(node("button",label),{onclick});
const binding={id:"frozen"};
const batch=node("div"),visited=[];
let dirty=false,allow=false,closed=false,stale=false;
const ctx=vm.createContext({
  node,btn,live:()=>true,name:(_s,i)=>"景"+i,fmt:String,option:(title,value)=>Object.assign(node("option",title),{value}),
  alive:()=>true,el:k=>k==="batch"&&batch,changed:()=>dirty,confirm:()=>allow,close:()=>{closed=true;}
});
for(const f of ["measureLink","residualReview"])vm.runInContext(extract("control_bundle",f),ctx);
vm.runInContext(extract("control_edit","reviewBatch"),ctx);
const state={data:{},table:(_headers,rows)=>({rows}),
  review:{
    load:async(b,index,opts)=>{
      assert.equal(b,binding);
      const entries=Array.from({length:60},(_,i)=>({index:i%2,track:"T"+i,length:i,dx:0,dy:i,rejected:i<10}));
      const filtered=entries.filter(r=>r.length>=opts.minimum&&(index===null||index===r.index)&&r.track.includes(opts.query));
      return {stale,offset:opts.offset,total:filtered.length,page_size:50,
        rows:filtered.slice(opts.offset,opts.offset+50),rejected:10,retained:50};
    },
    open:(r,items)=>visited.push([r.track,Array.from(items||[r],t=>t.track)])
  }
};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
  const panel=ctx.residualReview(state,{binding,cameras:[{index:0},{index:1}]});
  const [,form,out]=panel.children;
  const [scene,type,min,query]=form.children;
  type.value="all";
  const nav=()=>out.children[1],rows=()=>out.children[2].rows;
  panel.open=true;panel.ontoggle();await tick();
  assert.equal(rows().length,50);
  rows()[0][0].checked=true;rows()[0][0].onchange();
  find(nav(),"下一页").click();await tick();
  assert.equal(rows().length,10);
  find(nav(),"选中本页").click();
  find(nav(),"逐条复核 11 条").click();
  assert.deepEqual(visited[0],["T0",["T0",...Array.from({length:10},(_,i)=>"T"+(i+50))]]);
  find(nav(),"上一页").click();await tick();
  assert.equal(rows()[0][0].checked,true);
  scene.value="1";query.value="T5";min.value="57";scene.onchange();await tick();
  assert.equal(rows().length,2);
  assert.equal(find(nav(),"逐条复核 0 条").disabled,true);
  rows()[0][2].click();
  assert.equal(visited.at(-1)[0],"T57");
  stale=true;panel.ontoggle();await tick();
  assert.equal(rows()[0][0].disabled,true);
  assert.equal(rows()[0][2].disabled,true);
  assert.equal(find(nav(),"选中本页").disabled,true);
  let moved=-1;
  ctx.reviewBatch({pending:false},{left:4,review:{position:0,total:2,rejected:true,length:1.25,navigate:i=>{moved=i;}}});
  assert.equal(find(batch,"上一条").disabled,true);
  assert.match(batch.children[0].textContent,/第 5 景/);
  dirty=true;find(batch,"下一条").click();
  assert.equal(moved,-1);assert.equal(closed,false);
  allow=true;find(batch,"下一条").click();assert.equal(moved,1);assert.equal(closed,true);
  ctx.reviewBatch({},{});assert.equal(batch.hidden,true);

  // Cancel must keep the same solution and selection open. A slow response
  // from another target or camera version must not populate production.
  vm.runInContext(extract("control_bundle","downstream"),ctx);
  const history={value:binding.id},useCalls=[];
  let accepted=false,closedSolution=false,notice="";
  Object.assign(ctx,{
    current:{id:"task",region:{}},
    el:key=>key==="history"?history:null,action:(_s,fn)=>fn(),
    hint:text=>{notice=text;},dialog:{close(){closedSolution=true;}},
    api:async()=>({version:6}),
    window:{pairBatchUI:{
      automatic:()=>({added:[{left:"A",right:"B"}]}),oversized:()=>false
    },productionUI:{useSolution:async(...args)=>{useCalls.push(args);return accepted;}}}
  });
  const result={binding,cameras:["A","B"].map((image_id,index)=>({index,group:0,sensor:"nac",image_id,product_id:image_id}))};
  const session={...state,tid:"task",results:true,result};
  const [,tools,instructions,table]=ctx.downstream(session,result).children;
  const target=tools.children[0],use=find(tools,"带入影像处理"),bulk=find(tools,"按已保存组片批量生产 DEM");
  assert.ok(!bulk.hidden);
  ctx.current.region=null;
  assert.equal(find(ctx.downstream(session,result).children[1],"按已保存组片批量生产 DEM").hidden,true);
  target.value="multi";target.onchange();
  assert.match(instructions.textContent,/按影像范围出图/);
  ctx.current.region={};target.onchange();
  assert.match(instructions.textContent,/智能选片/);
  target.value="dem";find(tools,"全选").click();use.click();await tick();
  assert.match(notice,/取消带入/);assert(!closedSolution);
  assert(table.rows.every(row=>row[0].checked));
  assert(useCalls[0][6]());
  table.rows[1][0].checked=false;assert(!useCalls[0][6]());table.rows[1][0].checked=true;
  target.value="camera";assert(!useCalls[0][6]());
  bulk.click();await tick();
  assert(!closedSolution);assert.equal(useCalls[1][5],6);
  assert(useCalls[1][6]());history.value="new";assert(!useCalls[1][6]());
  history.value=binding.id;bulk.click();session.result=null;await tick();
  assert.equal(useCalls.length,2);
  session.result=result;accepted=true;use.click();await tick();
  assert(closedSolution);

  // Return via the saved combination. Re-read the active solution before
  // handing off, including when multiple solutions exist for the same network.
  vm.runInContext(extract("control_bundle","originalPairs"),ctx);
  const box=node("div"),recipeCalls=[];
  ctx.current.region=null;
  result.dem_recipe={files:[{id:"A"},{id:"B"}],pairs:[{left:"B",right:"A"}]};
  let updated=structuredClone(result);
  session.call=async url=>{assert.equal(url,"/frozen");return updated;};
  ctx.window.productionUI.useDemRecipe=async(data,valid)=>{
    assert.ok(valid());recipeCalls.push(data);return accepted;
  };
  closedSolution=false;
  ctx.originalPairs(session,{...result,stale:true},box);
  assert.equal(box.children.length,0);
  ctx.originalPairs(session,result,box);
  const original=box.children[0].children[0];
  assert.match(box.children[0].children[1].textContent,/按影像范围出图/);
  const scoped=node("div");
  ctx.window.productionUI.partitionScope=()=>({id:"R2C2"});
  ctx.originalPairs(session,result,scoped);
  assert.match(scoped.children[0].children[1].textContent,/已选分区/);
  delete ctx.window.productionUI.partitionScope;
  assert.equal(original.id,"jnt-use-recipe");
  const request=original.click();history.value="other";await request;
  assert.equal(recipeCalls.length,0);
  history.value=binding.id;
  updated.dem_recipe.pairs[0]={left:"A",right:"B"};
  await assert.rejects(original.click(),/版本已变化/);
  updated=structuredClone(result);updated.binding.id="another";
  await assert.rejects(original.click(),/版本已变化/);
  assert.equal(recipeCalls.length,0);
  updated=structuredClone(result);
  accepted=false;await original.click();assert.ok(!closedSolution);
  accepted=true;await original.click();assert.ok(closedSolution);
  assert.equal(recipeCalls.length,2);
  assert.equal(recipeCalls[1],updated);
})().catch(e=>{console.error(e);process.exitCode=1;});
