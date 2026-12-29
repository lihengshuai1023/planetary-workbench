"use strict";
// Offline, exercise the actual preview and result renderers with frozen inputs.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),test=require("node:test");
const legacy="旧运行没有联合相机解的完整溯源，无法排除相关性。";
const compare="仅作高程对照。区内高差只供比较，不参与平差或融合权重拟合，不能作为独立精度。";
function element(text=""){
  return {textContent:text,value:"",files:[],children:[],options:[{}],parentNode:{},classList:{add(){},toggle(){}},
    addEventListener(){},reset(){},close(){this.open=false;},showModal(){this.open=true;},scrollIntoView(){},
    replaceChildren(){this.children=[];},append(...kids){this.children.push(...kids);},
    setAttribute(k,v){this[k]=v;},add(item){this.value=item.value;}};
}
function ui(api){
  const nodes=new Map();
  function $(id){if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);}
  const context=vm.createContext({window:{},document:{createElementNS:()=>element()},$,current:{id:"test"},node:(tag,t)=>element(t),api,
    Option:class {constructor(text,value){this.value=value;}}});
  vm.runInContext(fs.readFileSync("planetary_workbench/web/height_check.js","utf8"),context);
  return {win:context.window,renderer:context.window.heightCheckUI,e:k=>$("hc-"+k)};
}
function text(el){return [el.textContent,...el.children.map(text)].join(" ");}
test("只有确定未启动且设置未变的占用才保留原检验预览",async()=>{
  for(const reason of ["busy","changed","stale","conflict","lost"]){
    const {e,renderer}=ui(async(path,method,options)=>{
      if(path.endsWith("/laser/history"))return {collections:[{name:"光斑",id:"dataset",frozen:"frozen",
        frame:"MOON_ME",core_by_role:{tune:3},comparison_only:true}]};
      if(path.endsWith("/production/plan"))return {snapshot:{laser:{n:3},warnings:[compare],layers:[{}],
        budget:{estimated_bytes:12345}},runnable:true,hash:"pinned"};
      assert.equal(options.hash,"pinned");
      if(reason==="changed")e("diameter").valueAsNumber=12;
      if(reason==="lost")throw Error("网络中断");
      throw Object.assign(Error("无法提交"),{status:reason==="stale"?400:409,production_busy:reason!=="conflict"});
    });
    await renderer.open({task_id:"test",id:"parent",snapshot:{title:"双景"}},{id:"dem",result:{raster:{resolution_m:4}}});
    await e("form").onsubmit({preventDefault(){}});
    const expected=text(e("checks"));
    assert.doesNotMatch(e("message").textContent,/undefined/);
    await e("start").onclick();
    const retained=reason==="busy";
    assert.equal(e("queue").hidden,!retained,reason);
    assert.equal(e("start").disabled,!retained,reason);
    assert.equal(e("check").hidden,retained,reason);
    assert.equal(text(e("checks")),retained?expected:"");
    if(retained)assert.match(text(e("message")),/保留检查结果.*队列/);
    if(reason==="lost")assert.match(text(e("message")),/避免重复提交/);
  }
});
test("普通双景高程对照预览保留来源限制，单轨不等于多轨",async()=>{
  for(const orbits of [1,12]){
    const laser=Object.freeze({comparison_only:true,orbits,n:20});
    const snapshot=Object.freeze({warnings:Object.freeze([compare,legacy,"点覆盖率不代表面积覆盖率。"]),
      laser,layers:[{}],budget:{estimated_bytes:1000}});
    const {e,renderer}=ui(async(path,method,options)=>{
      if(path.endsWith("/laser/history"))return {collections:[{...laser,name:"光斑",id:"dataset",frozen:"frozen",
        frame:"MOON_ME",core_by_role:{tune:20},core_orbits_by_role:{tune:orbits}}]};
      assert.ok(path.endsWith("/production/plan"));
      assert.equal(options.purpose,"tune");assert.equal(options.confirm_final,false);
      return {snapshot,runnable:true,hash:"fixed"};
    });
    await renderer.open({task_id:"test",snapshot:{title:"双景"}},{result:{raster:{resolution_m:4}}});
    assert.equal(e("role").disabled,true);
    assert.equal(e("confirm-row").hidden,true);
    await e("form").onsubmit({preventDefault(){}});
    const words=[e("count"),e("checks"),e("message")].map(text).join(" ");
    assert.doesNotMatch(words,/旧运行/);
    assert.match(words,/联合相机解.*独立/);
    assert.match(words,/仅作高程对照.*独立/);
    assert.equal(words.includes("轨间差异"),orbits===1);
    assert.equal(snapshot.warnings[1],legacy);
  }
});
test("结果按有效轨数说明限度，保留复用、来源及缺测告警，外部组不作轨道",()=>{
  const {renderer}=ui();
  for(const [orbits,status,ext] of [[1,"tuning"],[2,"tuning"],[0,"not_evaluated"],[1,"reused"],
    [1,"correlated"],[1,"external_samples",true]]){
    const related=Object.freeze(ext?[]:[...(status==="tuning"?[compare]:[]),legacy,"保留来源告警"]);
    const check=Object.freeze({status,related,external:ext?{}:null,cells:[0,1],coverage_cells:orbits?1:0,groups:{},
      layers:[{stats:orbits?{orbits,n:20,rmse:1}:null,count:20,valid:orbits?20:0,reasons:{}}]});
    const body=element();
    renderer.report(body,check,{orbits:12,comparison_only:status==="tuning"},element());
    const words=text(body);
    assert.doesNotMatch(words,/旧运行/);
    assert.equal(words.includes("轨间差异"),!ext&&orbits===1);
    if(!ext){assert.match(words,/联合相机解.*独立/);assert.match(words,/保留来源告警/);assert.ok(related.includes(legacy));}
    if(!orbits)assert.match(words,/无有效样本/);
    if(status==="reused")assert.match(words,/终检轨道已复用/);
    if(status==="tuning"){assert.match(words,/仅作高程对照/);assert.doesNotMatch(words,/观测组/);}
    if(ext)assert.doesNotMatch(words,/单轨|联合相机解/);
  }
});
test("同向偏差只显示本次有效检验的解释，不凭均值推定整图改正",()=>{
  const hint={title:"样本处 DEM 平均低 4 m",advice:"先核对高程基准和水平位置。",bias:-4};
  const report={cells:[0],coverage_cells:1,groups:{},diameter_m:0,status:"tuning",
    layers:[{stats:{n:20,rmse:Math.sqrt(17),minimum:-5,maximum:-3,bias:-4,median:-4},count:20,valid:20,reasons:{}}]};
  for(const [diameter_m,valid,show] of [[0,20,true],[5,20,false],[0,19,false]]){
    const body=element();
    ui().renderer.report(body,{...report,layers:[{...report.layers[0],valid}]},{},element(),{diameter_m},hint);
    assert.equal(text(body).includes(hint.title),show);
    assert.equal(text(body).includes(hint.advice),show);
  }
});
function renderCheck(check,laser={},options) {
  const body=element();
  ui().renderer.report(body,Object.freeze({cells:[0],coverage_cells:1,groups:{},steep_deg:20,
    layers:[{label:"DEM",stats:{n:20,rmse:1},count:20,valid:20,reasons:{}}],...check}),laser,element(),options);
  return text(body);
}
test("取样方式核对报告与冻结方案，零、小光斑和未知取值分开显示",()=>{
  const sample={status:"tuning",related:[]};
  const render=(value,options,extra)=>renderCheck({...sample,diameter_m:value,...extra},{},options);
  assert.match(render(0,{diameter_m:0},{quadrature:1}),/中心双线性取值/);
  assert.match(render(.001,{diameter_m:.001},{quadrature:36}),/直径 0\.001 m，36 点平均/);
  assert.match(render(0,{diameter_m:0}),/中心双线性取值/);
  assert.match(render(5,{diameter_m:5}),/直径 5 m/);
  assert.match(renderCheck(sample),/取样未核实/);
  assert.match(renderCheck(sample,{}, {diameter_m:5}),/直径 5 m（据冻结方案）/);
  for(const invalid of [null,false,"0",5,NaN,Infinity]){
    const words=render(invalid,{diameter_m:0});
    assert.match(words,/取样记录不一致/);assert.doesNotMatch(words,/中心双线性取值|直径 0 m/);
  }
  const external={...sample,status:"external_samples",purpose:"check",external:{independent:true},
    repeated:false,target_m:2,meets_sample_target:true,diameter_m:4};
  assert.doesNotMatch(renderCheck(external,{},{diameter_m:0}),/声明独立|独立性由用户声明|仅该样本符合/);
  const conflict=renderCheck({...external,quadrature:1},{},{diameter_m:4});
  assert.match(conflict,/取样点数.*暂停同点对照/);
  assert.doesNotMatch(conflict,/独立性由用户声明|仅该样本符合/);
});
test("外部点独立性证据或登记不完整时不得显示独立或样本达标",()=>{
  const complete={status:"external_samples",purpose:"check",repeated:false,related:[],external:{independent:true},
    target_m:2,meets_sample_target:true};
  for(const changes of [{external:{}},{external:{independent:1}},{repeated:true},{repeated:undefined},
    {related:undefined},{related:null},{related:["同源"]},{purpose:"tune"}]){
    const words=renderCheck({...complete,...changes});
    assert.doesNotMatch(words,/独立性由用户声明|仅该样本符合|undefined/);
    assert.match(words,/相关性未排除|待核/);
  }
  assert.match(renderCheck(complete),/独立性由用户声明.*仅该样本符合/);
  assert.doesNotMatch(renderCheck({...complete,target_m:.1}),/仅该样本符合/);
});
test("缺少轨数不能显示为零，零有效点保留对照用途和候选轨数",()=>{
  const words=renderCheck({status:"tuning",related:[]});
  assert.match(words,/未知 \/ 未知 轨/);
  assert.match(words,/DEM 20 未知/);
  assert.doesNotMatch(words,/undefined/);
  const empty=renderCheck({status:"not_evaluated",related:[],layers:[
    {label:"DEM",count:20,valid:0,stats:null,reasons:{}}]}, {comparison_only:true,orbits:12});
  assert.match(empty,/仅作高程对照 · 无有效样本/);
  assert.match(empty,/0 \/ 12 轨/);
  assert.match(empty,/DEM 0 0/);
});
test("有值轨数超过候选数、未知和仅部分轨有值分别处理",()=>{
  const stats={n:20,orbits:2,minimum:-3,maximum:-3,rmse:3,bias:-3};
  const check={status:"tuning",related:[],layers:[{label:"DEM",count:22,valid:20,stats,reasons:{}}]};
  const bad=renderCheck(check,{orbits:1});
  assert.match(bad,/统计记录不一致/);
  assert.doesNotMatch(bad,/2 \/ 1 轨|最大绝对高差|高差 RMSE 3/);
  assert.equal(ui().renderer.peak(check,{orbits:1}),null);
  assert.match(renderCheck(check,{}),/2 \/ 未知 轨/);
  assert.match(renderCheck(check,{orbits:3}),/2 \/ 3 轨/);
  const ext={...check,external:{orbits:3,independent:true},purpose:"check",status:"external_samples",
    repeated:false,meets_sample_target:true,target_m:4};
  assert.doesNotMatch(renderCheck(ext,{orbits:2}),/仅该样本符合|高差 RMSE 3/);
  assert.match(renderCheck(ext,{orbits:3}),/仅该样本符合/);
});
test("统计同时显示最大绝对高差，单点占主要平方和时提示，缺值和伪统计不作判定",()=>{
  const {renderer}=ui();
  const layer={label:"DEM",valid:4,count:4,stats:{n:4,minimum:-6,maximum:2,rmse:Math.sqrt(10)},reasons:{}};
  const report={layers:[layer],status:"tuning",related:[]};
  const words=renderCheck(report);
  assert.match(words,/最大绝对高差 6 m/);assert.match(words,/高差平方和的 90%/);
  assert.doesNotMatch(words,/邻域不全/);
  assert.equal(renderer.peak(report).magnitude,6);
  for(const change of [{n:3},{rmse:0},{minimum:null},{maximum:NaN},{maximum:-7},{rmse:7},{rmse:1}]){
    const input={...report,layers:[{...layer,stats:{...layer.stats,...change}}]};
    assert.equal(renderer.peak(input),null);
    assert.doesNotMatch(renderCheck(input),/最大绝对高差|平方和/);
  }
  assert.equal(renderer.peak({layers:[]}),null);
  assert.equal(renderer.peak({layers:[{valid:2,stats:{n:2,rmse:0,minimum:0,maximum:0}}]}).magnitude,0);
  assert.match(renderCheck({...report,layers:[{...layer,count:5,reasons:{missing_neighbour:1}}]}),/邻域不全 1.*未区分区内缺测和边界裁切/s);
  const border={...layer,count:6,reasons:{outside:0,edge:2,missing_cell:0,missing_neighbour:0},mask_edge:{centre:1,neighbour:1}};
  assert.match(renderCheck({...report,layers:[border]}),/边界 2.*所在格中心在区外 1 点.*插值邻格在出图范围外 1 点/s);
  assert.doesNotMatch(renderCheck({...report,layers:[{...border,count:4}]}),/所在格中心在区外/);
});
test("影像范围的高程检验只使用此版 DEM 的点集，返回时再次核对版本",async()=>{
  const image={run:"a".repeat(32),hash:"b".repeat(64),step:"merged",sha256:"c".repeat(64)};
  const region={kind:"image"}, task_id="test", item={name:"出图光斑",id:"match",frozen:"freeze",
    frame:"MOON_ME",core_by_role:{tune:5},comparison_only:true};
  for(const fault of ["missing","other","stale","ok"]){
    let reads=0,request;
    const {e,renderer,win}=ui(async(path,method,data)=>{
      assert.ok(path.endsWith("/laser/history"));
      assert.equal(method,"POST");
      assert.deepEqual({...data.dem_scope},image);
      assert.deepEqual(Object.keys(data),["dem_scope"]);
      reads++;
      return {dem_scope:reads===1||fault==="ok"?image:fault==="missing"?undefined:
        fault==="other"?{...image,run:"e".repeat(32)}:{...image,sha256:"d".repeat(64)},
        collections:[{...item,id:"old",previous:true},{...item,id:"unknown"},{...item,previous:false}]};
    });
    win.laserUI={open(r){request=r;}};
    await renderer.open({task_id,id:image.run,hash:image.hash,snapshot:{title:"合并 DEM",output_scope:"images",region}},
      {id:image.step,files:[{role:"diagnostic",sha256:"other"},{role:"product",sha256:image.sha256}],result:{raster:{resolution_m:5}}});
    assert.match(e("info").textContent,/出图范围/);
    assert.equal(e("data").value,"match");assert.equal(e("check").disabled,false);
    await e("laser").onclick();
    assert.deepEqual({...request.dem},image);assert.equal(request.region,region);
    await request.resume(item);
    assert.equal(reads,2);
    if(fault==="ok")assert.equal(e("check").disabled,false);
    else {
      assert.equal(e("data").value,"");assert.equal(e("check").disabled,true);
      assert.match(text(e("message")),/出图范围无法核对/);
    }
  }
});

test("从光斑管理返回保留 DEM 和取样值，重查分组且不自动沿用确认",async()=>{
  for(const end of ["same","other","changed","missing","error","stale"]){
    let selected,opened,history=0,plans=0;
    const item={name:"A",id:"A",frozen:"revA",frame:"MOON_ME",core_by_role:{tune:5},comparison_only:true};
    const other={...item,id:"B",name:"B",frozen:"revB"};
    const {win,renderer,e}=ui(async(path)=>{
      if(path.endsWith("/laser/history")){
        history++;
        if(history===1)return {collections:[item]};
        if(end==="error")throw Error("读取失败");
        if(end==="missing")return {collections:[other]};
        return {collections:[other,end==="changed"?{...item,frozen:"a2"}:item]};
      }
      assert.ok(path.endsWith("/production/plan"));plans++;
      return {snapshot:{laser:{n:5},warnings:[compare],layers:[{}],budget:{estimated_bytes:1000}},runnable:true,hash:"original"};
    });
    win.laserUI={open(request){opened=request.id;selected=request.resume;}};
    const open=id=>renderer.open({task_id:"test",id,snapshot:{title:"DEM"}},{id:"dem",result:{raster:{resolution_m:4}}});
    await open("12345678z");e("diameter").value="5";e("diameter").valueAsNumber=5;
    await e("form").onsubmit({preventDefault(){}});
    assert.equal(e("start").hidden,false);
    e("confirm").checked=true;
    await e("laser").onclick();
    assert.equal(opened,"A");assert.equal(e("confirm").checked,false);
    assert.equal(e("start").hidden,true);assert.equal(e("queue").hidden,true);
    if(end==="stale"){
      renderer.close();await open("87654321z");await selected(item);
      assert.equal(history,2);assert.match(e("info").textContent,/87654321/);continue;
    }
    await selected(end==="other"?other:undefined);
    assert.equal(history,2);assert.equal(plans,1);
    assert.equal(e("diameter").value,"5");assert.match(e("info").textContent,/12345678/);
    assert.equal(e("start").hidden,true);assert.equal(e("confirm").checked,false);
    if(["missing","changed","error"].includes(end)){
      assert.equal(e("data").value,"");assert.equal(e("check").disabled,true);
      assert.match(text(e("message")),/请重新选择|读取失败/);
    }else{
      assert.equal(e("data").value,end==="other"?"B":"A");
      assert.equal(e("role").disabled,true);assert.equal(e("check").disabled,false);
    }
  }
});
test("外部点有坡度或参照误差方面的反证时不采用旧目标判定，保留可核对的样本高差",()=>{
  const sample={status:"external_samples",purpose:"check",repeated:false,related:[],target_m:3,meets_sample_target:true,
    layers:[{label:"DEM",stats:{n:1,rmse:2},count:5,valid:1,reasons:{valid:1}}]};
  for(const changes of [{unknown_slope:1},{max_projected_sigma_m:5},{max_projected_sigma_m:3-1e-13},
    {max_projected_sigma_m:null},{max_sigma_m:3}]){
    const words=renderCheck({...sample,external:{independent:true,...changes}});
    assert.doesNotMatch(words,/仅该样本符合|样本超限/);
    assert.match(words,/高差 RMSE 2 m/);
    assert.match(words,/坡度影响|参照高程误差|待核/);
  }
  for(const changes of [{},{unknown_slope:0,max_projected_sigma_m:2.9}]){
    assert.match(renderCheck({...sample,external:{independent:true,...changes}}),/仅该样本符合/);
  }
});
test("有效数和统计数或原因明细矛盾时隐藏旧高差和从属统计",()=>{
  const stats={n:1,rmse:2.5,maximum:2.5,minimum:2.5};
  for(const changes of [{valid:0},{reasons:{valid:0}},{reasons:{edge:5}},{stats:{n:2,rmse:2.5}}]){
    const layer={label:"DEM",count:5,valid:1,stats,...changes};
    const sample={status:"external_samples",purpose:"check",repeated:false,related:[],external:{independent:true},
      target_m:3,meets_sample_target:true,layers:[layer],groups:{gentle:{count:1,valid:1,stats}}};
    const words=renderCheck(sample);
    assert.match(words,/不一致/);
    assert.doesNotMatch(words,/2\.5|仅该样本符合|样本超限|最大绝对高差/);
    assert.equal(ui().renderer.peak(sample),null);
  }
});
test("有值分区使用西南为零号的实际区格，记录不完整时不改原缩略图",()=>{
  const {renderer}=ui(), laser={area:[0,1,255],orbits:2};
  const report={cells:[[0,1,1,2],[1,1,0,null],[255,1,1,4]],coverage_cells:2,
    layers:[{count:3,valid:2,stats:{n:2,orbits:2}}]};
  const target=element();renderer.previewBins(target,report,laser);
  assert.match(target.title,/不表示全区有值/);
  assert.match(text(target),/有值分区 2\/3/);
  assert.equal(target.children[0].children[1].d,"M0.5 120.5h7v7h-7zM120.5 0.5h7v7h-7z");
  for(const changes of [{cells:[]},{cells:[[0,1,1,2],[1,1,0,null],[1,1,1,4]]},
    {cells:[[0,1,1,2],[1,1,0,0],[255,1,1,4]]},{coverage_cells:3},{layers:[{valid:1,count:3}]},
    {cells:[[0,1,1,2],[1,1,0,null],[256,1,1,4]]}]){
    const original=element();
    renderer.previewBins(original,{...report,...changes},laser);
    assert.equal(original.children.length,0);
  }
});
test("逐轨明细只用同一次检验对应的点数与取样方式",()=>{
  const {renderer}=ui(),profile={note:"轨道分布提示",rows:[
    {orbit:10255,count:10,valid:10,bias_m:-1,rmse_m:1,peak_m:1},
    {orbit:4346,count:1,valid:0,bias_m:null,rmse_m:null,peak_m:null},
    {orbit:7475,count:1,valid:1,bias_m:2,rmse_m:2,peak_m:2}],used:2,count:12,valid:11};
  function render(p,d,method={diameter_m:0}){
    const body=element();
    renderer.report(body,{status:"tuning",related:[],purpose:"tune",...method,cells:[],groups:{},
      layers:[{label:"主图",count:12,valid:11,stats:{n:11,orbits:2},reasons:{}}]},
      {orbits:3,comparison_only:true},element(),{diameter_m:d},undefined,p);
    return text(body);
  }
  assert.match(render(profile,0),/轨道分布提示.*逐轨明细.*10255 10\/10 -1 1 1.*4346 0\/1 — — —/);
  for(const [d,n] of [[0,1],[5,36]]){
    for(const base of [{},{diameter_m:d}]){
      assert.match(render(profile,d,{...base,quadrature:n}),/逐轨明细/);
      for(const invalid of [n===1?36:1,null,true,"1",0,1.5]){
        const words=render(profile,d,{...base,quadrature:invalid});
        assert.match(words,/取样记录不一致.*取样点数/);
        assert.doesNotMatch(words,/逐轨明细|轨道分布提示|中心双线性取值|据冻结方案/);
      }
    }
  }
  assert.doesNotMatch(render(profile,5),/轨道分布提示/);
  assert.doesNotMatch(render({...profile,valid:12},0),/轨道分布提示/);
});
test("主层没有有效值时不展示历史分组中残留的统计",()=>{
  const words=renderCheck({status:"not_evaluated",related:[],layers:[{label:"DEM",valid:0,count:5,stats:null}],
    groups:{gentle:{count:2,valid:1,stats:{n:1,rmse:2.5}}}});
  assert.doesNotMatch(words,/2\.5/);
  assert.match(words,/不一致/);
  assert.match(words,/缓坡 0 0/);
});
test("冻结点数核对完整候选，不能把有效点数、分组和同点交集当作冻结点数",()=>{
  const stats={n:6,orbits:2,rmse:2,minimum:-2,maximum:-2};
  const r={status:"external_samples",external:{independent:true},purpose:"check",target_m:3,
    repeated:false,related:[],meets_sample_target:true,n_common:3,coverage_cells:1,cells:[[0,7,6,2]],
    layers:[{label:"成品",valid:6,count:7,stats,reasons:{edge:1},all_common:{n:3,rmse:1}}],
    groups:{gentle:{count:3,valid:2,stats:{n:2,rmse:2.5}}}};
  const laser={n:7,orbits:2,area:[0]};
  const good=renderCheck(r,laser);
  assert.match(good,/6 \/ 7 点有效.*仅该样本符合.*缓坡 2 .*2\.5/);
  for(const n of [6,5,8,"7",true]){
    const bad={...laser,n},words=renderCheck(r,bad);
    assert.match(words,/冻结点集.*不一致/);
    assert.doesNotMatch(words,/独立性由用户声明|仅该样本符合|高差 RMSE 2|2\.5|6 \/ 7 点有效/);
    const {renderer}=ui(),btn=element();
    assert.equal(renderer.peak(r,bad),null);
    renderer.previewBins(btn,r,bad);
    assert.equal(btn.children.length,0);
  }
});
test("冻结用途、独立性及既往使用有冲突时只展示高差，旧版缺可选字段可回看",()=>{
  const r=Object.freeze({status:"external_samples",external:{independent:true,max_sigma_m:.2},purpose:"check",
    repeated:false,related:[],assessment:"proof",target_m:3,meets_sample_target:true,diameter_m:0,
    layers:[{label:"DEM",count:7,valid:6,stats:{n:6,rmse:2}}]});
  function render(laser={},options={},frozen,report=r){
    const body=element();
    ui().renderer.report(body,report,laser,element(),{diameter_m:0,...options},undefined,undefined,undefined,frozen);
    return text(body);
  }
  assert.match(render(),/独立性由用户声明.*仅该样本符合/);
  assert.match(render({n:7,kind:"external",independent:true},{purpose:"check",confirm_final:true},
    {target_m:3,related:[],repeated:false,assessment:"proof"}),/仅该样本符合/);
  for(const args of [[{independent:false}],[{purpose:"tune"}],[{kind:"csv"}],[{max_sigma_m:2}],
    [{collection:"a"},{collection:"b"}],[{reviewed:"v1"},{reviewed:"v2"}],
    [{},{purpose:"tune"}],[{},{confirm_final:false}],[{},{external:false}],
    [{},{},{target_m:2}],[{},{},{assessment:"other"}],[{},{},{repeated:true}],[{},{},{related:["参与拟合"]}]]){
    const words=render(...args);
    assert.doesNotMatch(words,/独立性由用户声明|仅该样本符合|样本超限/);
    assert.match(words,/冻结.*高差 RMSE 2 m/);
  }
  const held={...r,status:"held_out",meets_sample_target:null};
  delete held.external;
  assert.match(render({}, {}, {},held),/整轨留出/);
  const compareOnly=render({comparison_only:true},{},{},held);
  assert.match(compareOnly,/仅作高程对照.*高差 RMSE 2 m/);
  assert.doesNotMatch(compareOnly,/整轨留出/);
  const layers=[...r.layers,{label:"NAC",count:8,valid:1,stats:{n:1,rmse:3.5}}];
  const sourceMismatch=render({n:7},{},{},{...r,layers});
  assert.match(sourceMismatch,/统计记录不一致.*高差 RMSE 2 m.*仅该样本符合/);
  assert.doesNotMatch(sourceMismatch,/3\.5|共同有效点/);
  const empty=render({n:7},{},{},{...r,layers:[{label:"DEM",count:7,valid:0}]});
  assert.doesNotMatch(empty,/独立性由用户声明|仅该样本符合/);
});
