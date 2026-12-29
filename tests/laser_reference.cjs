"use strict";
// Exercise the two dialogs with local responses only. No map, worker, network or real task data.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),test=require("node:test");
class Element{
  constructor(tag,text=""){
    this.tag=tag;this.textContent=text;this.value="";this.children=[];this.style={};
    this.classList={toggle(){},contains(){return false;}};
  }
  get valueAsNumber(){return Number(this.value);}
  get textContent(){return this._text;}
  set textContent(value){this._text=value;this.children=[];}
  querySelector(tag){return this.children.find(e=>e.tag===tag)||null;}
  get rows(){return this.children;}
  setAttribute(key,value){this[key]=value;}
  removeAttribute(key){delete this[key];}
  append(...nodes){this.children.push(...nodes);}
  add(item){this.append(item);}
  replaceChildren(...nodes){this.children=nodes;}
  addEventListener(){}
  querySelectorAll(){return [];}
  reportValidity(){return true;}
  reset(){}
  close(){this.open=false;}
  showModal(){this.open=true;}
  scrollIntoView(){}
}
function fixture(script){
  const elements=new Map(),timers=new Set(),saves=[];
  function $(id){if(!elements.has(id))elements.set(id,new Element(id));return elements.get(id);}
  const el=k=>$((script==="laser"?"lx-":"dem-")+k);
  const context=vm.createContext({$,window:{},Option:class extends Element{constructor(text,value){super('option',text);this.value=value;}},node:(...args)=>new Element(...args),
    current:{name:"地形",id:"first",revision:2,region:null},taskTicket:1,dirty:false,referenceDemDraft:null,
    status(){},edited(){},renderReferenceDem(){},humanBytes:String,loadCatalog:async()=>{},fail(){},
    saveTask:async()=>saves.push(context.current.id),
    setTimeout(fn){if(script==="laser")fn();else timers.add(fn);return fn;},clearTimeout:fn=>timers.delete(fn)});
  vm.runInContext(fs.readFileSync("planetary_workbench/web/"+script+".js","utf8"),context);
  return {context,el,$,saves,timers};
}
const dem={id:"d",path:"/old.tif",candidate:true,bound:true,checked_at:"checked",
  coverage:{status:"boundary_samples_inside",detail:"通过"}};
test("本地 DEM 可先绑定，保留高程确认和版本复核，区域覆盖留给方案验证",async()=>{
  for(const area of [null,{kind:"rectangle"}])for(const variant of ["ok","dirty","stale","invalid","changed"]){
    const {context,el,$,saves}=fixture("reference");
    context.current.region=area;
    const coverage={status:area?"boundary_samples_outside":"not_checked",detail:"研究区边界超出参考地形"};
    const item={...dem,coverage,file_version:"original",candidate:variant!=="invalid"};
    let latest=item;
    context.api=async()=>[latest];
    context.saveTask=async()=>{
      saves.push(context.referenceDemDraft.product_id);context.current.reference_dem=context.referenceDemDraft;
      context.dirty=false;return true;
    };
    await $("prod-local-dem").onclick();
    assert.equal(el("bind").disabled,true);
    assert.equal(el("accept").checked,false);
    if(variant==="invalid"){
      assert.equal(el("confirm").hidden,true);
      assert.deepEqual(saves,[]);
      continue;
    }
    assert.equal(el("confirm").hidden,false);
    assert.match(el("coverage").textContent,/按影像出图/);
    if(variant==="dirty")context.dirty=true;
    if(variant==="stale")latest={...item,file_version:"new"};
    if(variant==="changed")latest={...item,coverage:dem.coverage};
    el("accept").checked=true;el("accept").onchange();
    assert.equal(el("bind").disabled,variant==="dirty");
    el("bind").onclick();await new Promise(setImmediate);
    assert.deepEqual(saves,variant==="ok"?["d"]:[]);
    assert.equal(el("dialog").open,variant!=="ok");
    assert.equal(context.current.region,area);
    if(["changed","stale"].includes(variant))assert.equal(el("accept").checked,false);
  }
});
test("DEM 绑定核对期间切任务或重开，旧结果不能写入新草稿",async()=>{
  for(const other of [false,true]){
    const {context,el,$,saves}=fixture("reference");
    context.api=async()=>[dem];
    await $("study-local-dem").onclick();
    let resolve;
    context.api=()=>new Promise(done=>{resolve=done;});
    el("accept").checked=true;el("bind").onclick();
    context.taskTicket++;
    if(other)context.current={id:"second",revision:1};
    resolve([dem]);await new Promise(setImmediate);
    assert.equal(context.referenceDemDraft,null);
    assert.deepEqual(saves,[]);
    assert.equal(el("dialog").open,false);
  }
});
test("误选 DOM 时保留错误原因，历史下拉框明确提示改选且不替换当前绑定",async()=>{
  const {context,el,$,saves}=fixture("reference");
  const bad={...dem,id:"other",path:"/dom.tif",candidate:false,blockers:["DOM不能作为参考地形"],bound:false};
  context.api=async(path,m)=>m==="POST"?bad:[dem];
  await $("study-local-dem").onclick();
  el("path").value=bad.path;el("path").oninput();
  await el("import").onsubmit({preventDefault(){}});
  assert.equal(el("history").value,"");
  assert.equal(el("history").title,"");
  assert.match(el("history").children[0].textContent,/改选已检查的 DEM/);
  assert.match(el("coverage").textContent,/DOM/);
  assert.equal(el("bind").disabled,true);
  el("history").value=dem.id;el("history").onchange();
  assert.equal(el("filename").textContent,"old.tif");
  assert.equal(el("accept").checked,false);
  assert.deepEqual(saves,[]);
});
test("旧记录可原位核对交付图层，更新后仍需确认高程声明",async()=>{
  const {context,el,$,saves}=fixture("reference");
  let item={...dem,candidate:false,blockers:["旧记录未核对图层用途"],recheck_role:true}, sent=[];
  context.api=async(path,m,body)=>{
    if(m!=="POST")return [item];
    sent.push({...body});
    return item={...dem,file_version:"new"};
  };
  await $("study-local-dem").onclick();
  const b=el("coverage").querySelector("button");
  assert.match(b.textContent,/重新检查这份 DEM/);
  assert.equal(el("bind").disabled,true);
  await b.onclick();
  assert.deepEqual(sent,[{path:dem.path}]);
  assert.equal(el("coverage").querySelector("button"),null);
  assert.equal(el("accept").checked,false);
  assert.equal(el("bind").disabled,true);
  assert.deepEqual(saves,[]);
});
test("缓冲 DEM 须独立检查，重复点击、任务变更和检查结果被替换都不继承确认",async()=>{
  for(const variant of ["normal","switch","replace","dirty"]){
    const {context,el,$,saves}=fixture("reference");
    const item={...dem,file_version:"raw",edge_warning:"边缘需要高程",buffer:{token:"source",path:"/buffer.tif",version:"v2"}};
    const checked={...dem,id:"padded",bound:false,path:item.buffer.path,file_version:"v2",checked_at:"later"};
    let resolve,list=[item],sent=[];
    context.api=async(path,m,body)=>{
      if(m==="POST"){sent.push({...body});return new Promise(done=>{resolve=done;});}
      return list;
    };
    await $("study-local-dem").onclick();
    const b=el("coverage").querySelector("button");
    assert.match(b.textContent,/检查带缓冲/);
    el("accept").checked=true;
    if(variant==="dirty"){
      context.dirty=true;b.onclick();assert.equal(sent.length,0);continue;
    }
    const result=b.onclick();b.onclick();
    assert.equal(el("accept").checked,false);
    assert.deepEqual(sent,[{path:item.path,buffer_token:"source"}]);
    if(variant==="switch"){context.current={id:"changed",revision:1};context.taskTicket++;}
    list=[item,variant==="replace"?{...checked,path:"/unexpected.tif"}:checked];
    resolve(checked);await result;await new Promise(setImmediate);
    if(variant==="normal"){
      assert.equal(el("history").value,checked.id);
      assert.equal(el("path").value,checked.path);
      assert.equal(el("history").children.length,3);
      assert.equal(el("coverage").querySelector("button"),null);
    }else if(variant==="switch")assert.equal(el("dialog").open,false);
    else {assert.equal(el("candidate").hidden,true);assert.match(el("status").textContent,/更改|变化/);}
    assert.equal(el("bind").disabled,true);
    assert.equal(el("accept").checked,false);
    assert.deepEqual(saves,[]);
  }
});
test("保留未检查的 DEM 路径时，切回本地不会同时选中已绑定的另一文件",async()=>{
  const {context,el,$}=fixture("reference");
  context.api=async path=>path.endsWith("download")?{running:false}:[dem];
  await $("study-local-dem").onclick();
  el("path").value="/new.tif";el("path").oninput();
  await el("lola-tab").onclick();await el("local-tab").onclick();
  assert.equal(el("path").value,"/new.tif");
  assert.equal(el("candidate").hidden,true);
});
test("DEM 未检查路径的尾空格不能导致历史误命中或提交另一文件",async()=>{
  const {context,el,$}=fixture("reference"),sent=[];
  context.api=async(path,method,body)=>{
    if(method==="POST"){sent.push(body.path);throw Error("请选择 GeoTIFF");}
    return path.endsWith("download")?{running:false}:[dem];
  };
  await $("study-local-dem").onclick();
  const exact=dem.path+"  ";
  el("path").value=exact;el("path").oninput();
  await el("lola-tab").onclick();await el("local-tab").onclick();
  assert.equal(el("candidate").hidden,true);
  await el("import").onsubmit({preventDefault(){}});
  assert.deepEqual(sent,[exact]);assert.equal(el("path").value,exact);
});
test("来源切换后保留手选的历史 DEM，重读检查且需要重新确认",async()=>{
  const {context,el,$}=fixture("reference");
  const chosen={...dem,id:"second",path:"/second.tif",band:{unit:"m"},bound:false};
  let list=[dem,chosen];
  context.api=async path=>path.endsWith("download")?{running:false}:list;
  await $("study-local-dem").onclick();
  el("history").value=chosen.id;el("history").onchange();
  el("accept").checked=true;el("accept").onchange();
  assert.equal(el("bind").disabled,false);
  await el("lola-tab").onclick();await el("local-tab").onclick();
  assert.equal(el("history").value,chosen.id);
  assert.equal(el("filename").textContent,"second.tif");
  assert.equal(el("history").title,chosen.path);
  assert.match(el("properties").textContent,/像元值.*m/);
  assert.equal(el("accept").checked,false);
  assert.equal(el("bind").disabled,true);
  await el("lola-tab").onclick();list=[dem];await el("local-tab").onclick();
  assert.equal(el("candidate").hidden,true);
  assert.equal(el("history").value,"");
  assert.match(el("status").textContent,/重新/);
});
test("绑定未保存时不让通用保存绕过复查，原 DEM 和对话框所选文件均保留",async()=>{
  const {context,el,$}=fixture("reference");
  const next={...dem,id:"second",path:"/second.tif",bound:false};
  const original={product_id:dem.id,height_units:"m",height_reference:"sphere_1737400"};
  context.current.reference_dem=context.referenceDemDraft=original;
  context.edited=()=>{context.dirty=context.referenceDemDraft?.product_id!==original.product_id;};
  context.api=async()=>[dem,next];
  let attempts=0;
  context.saveTask=async()=>{attempts++;$("validation").textContent="保存失败";return false;};
  await $("study-local-dem").onclick();
  el("history").value=next.id;el("history").onchange();
  el("accept").checked=true;el("bind").onclick();
  await new Promise(setImmediate);
  assert.equal(context.referenceDemDraft,original);
  assert.equal(context.dirty,false);
  assert.equal(el("save").hidden,true);
  assert.equal(el("history").value,next.id);
  assert.match(el("status").textContent,/保存失败/);
  context.api=async()=>[dem];
  el("bind").onclick();await new Promise(setImmediate);
  assert.equal(attempts,1);
  assert.equal(el("candidate").hidden,true);
  assert.match(el("status").textContent,/重新/);
});
test("再次下载中止或失败后不保留之前的勾选确认",async()=>{
  const {context,el,$}=fixture("reference");
  context.current.region={};
  const product={id:"LDEM_4",resolution_m:10,bytes:40};
  let count=0;
  context.api=async(path,method)=>{
    if(path.endsWith("lola"))return {items:[product],warnings:[]};
    if(method==="POST")return ++count===1?{running:false,candidate:dem,revision:2,path:dem.path}:
      {running:false,error:"转换失败"};
    return {running:false};
  };
  await $("study-lola").onclick();
  el("rows").rows[0].children[0].children[0].children[0].onchange();
  el("download").onclick();await new Promise(setImmediate);
  el("accept").checked=true;el("accept").onchange();
  assert.equal(el("bind").disabled,false);
  el("download").onclick();await new Promise(setImmediate);
  assert.equal(el("candidate").hidden,true);
  assert.equal(el("bind").disabled,true);
  assert.equal(el("accept").checked,false);
  assert.match(el("status").textContent,/转换失败/);
});
test("LOLA 启动回执丢失后仅重读同版本同产品的进度，不重发请求或采用旧候选",async()=>{
  for(const kind of ["running","other","old","finished","directory","sibling"]){
    const {context,el,$,timers}=fixture("reference");
    context.current.region={};
    const product={id:"LDEM_4",resolution_m:10,bytes:40};
    let starts=0;
    context.api=async(path,method)=>{
      if(path.endsWith("lola"))return {items:[product],warnings:[]};
      if(method==="POST"){starts++;throw Error("下载请求回执丢失");}
      if(!starts)return {running:false};
      return {running:kind!=="finished",revision:kind==="old"?1:2,id:"registered",
        product_id:kind==="other"?"LDEM_16":product.id,stage:"下载中",candidate:dem,path:"/data/LDEM_4.tif"};
    };
    await $("study-lola").onclick();
    el("rows").rows[0].children[0].children[0].children[0].onchange();
    el("directory").value=kind==="directory"?"/other":kind==="sibling"?"/data ":"/data/";
    el("download").onclick();await new Promise(setImmediate);
    assert.equal(starts,1);
    assert.equal(el("job").hidden,kind!=="running");
    assert.equal(timers.size,kind==="running"?1:0);
    assert.equal(el("candidate").hidden,true);
    if(kind==="running"){
      assert.equal(el("products").hidden,true);
      assert.equal(el("stop").disabled,false);
      assert.equal(el("download").disabled,true);
    }else assert.match(el("status").textContent,/回执丢失/);
  }
});
test("核对到确认之间同名同时间的文件被替换，不允许绑定",async()=>{
  const {context,el,$,saves}=fixture("reference");
  context.api=async()=>[{...dem,file_version:"before"}];
  await $("study-local-dem").onclick();
  context.api=async()=>[{...dem,file_version:"after"}];
  el("accept").checked=true;el("bind").onclick();
  await new Promise(setImmediate);
  assert.deepEqual(saves,[]);
  assert.equal(el("candidate").hidden,true);
  assert.match(el("status").textContent,/重新导入/);
});
test("重新查看上次下载时须核实当前文件和登记状态",async()=>{
  const {context,el,$}=fixture("reference");
  context.api=async path=>path.endsWith("download")?{running:false,candidate:dem,revision:2,path:dem.path}:[];
  await $("study-lola").onclick();
  assert.equal(el("candidate").hidden,true);
  assert.match(el("status").textContent,/重新|变更/);
});
test("停止已完成后，迟到的旧进度不能重启轮询",async()=>{
  const {context,el,$,timers}=fixture("reference");
  const job={id:"job",product_id:"LDEM",running:true,stage:"下载中"};
  context.api=async()=>job;
  await $("study-lola").onclick();
  let resolve;
  context.api=path=>path.endsWith("stop")?{...job,running:false,cancelled:true,stage:"已停止"}:
    new Promise(done=>{resolve=done;});
  const [tick]=timers;timers.delete(tick);
  const poll=tick();
  await el("stop").onclick();
  resolve(job);await poll;
  assert.equal(el("job").hidden,true);
  assert.equal(timers.size,0);
});

const sets=["new","old"].map(id=>({id,name:id,stats:{core:5,orbits:1},area:{buffer_m:0},warnings:[]}));
const split=collection=>({collection,reviewed:"abcdef",options:{manual:{}},groups:[[1,"control",5,5]],
  summary:{control:{orbits:1},tune:{},check:{},omit:{}}});
const view=id=>({meta:sets.find(m=>m.id===id),region:null,orbit_sources:[],frozen:{...split(id),created:"done"}});
function laser(response){
  const f=fixture("laser");
  f.context.api=async(path,method,data)=>{
    const op=path.split("/").pop();
    return response(op,data)??(op==="history"?{collections:sets,issues:[]}:op==="view"?view(data.collection):{running:false});
  };
  return {...f,open:f.context.window.laserUI.open};
}
test("按 DEM 范围取点只恢复范围一致的点集，不能接管另一个范围的作业",async()=>{
  const dem={run:"d".repeat(32),hash:"1".repeat(64),step:"dem",sha256:"2".repeat(64)};
  for(const fault of ["ok","stale","job","history"]){
    const visits=[];
    const {open,el}=laser((op,data)=>{
      if(op==="status")return {id:"running",operation:"estimate",running:fault==="job"};
      assert.deepEqual({...data.dem_scope},dem);
      if(op==="history")return {dem_scope:fault==="history"?{...dem,hash:"3".repeat(64)}:dem,
        collections:[{...sets[0],previous:true},{...sets[0],id:"unknown"},{...sets[1],previous:false}],issues:[]};
      visits.push(data.collection);
      return {...view(data.collection),previous:fault==="stale"};
    });
    await open({resume(){},id:"new",dem,region:null});
    if(fault==="job"||fault==="history"){
      assert.deepEqual(visits,[]);assert.equal(el("stop").hidden,true);
      assert.match(el("status").textContent,fault==="job"?/另一范围/:/范围与当前检验/);
    }else{
      assert.deepEqual(visits,["old"]);
      if(fault==="stale")assert.match(el("status").textContent,/出图范围不符/);
      else assert.equal(el("history").value,"old");
      assert.equal(el("fit").textContent,"定位出图范围");
    }
  }
});

test("重开对话框后，继续显示分组作业的实际点集",async()=>{
  let polling=false;
  const job={id:"job",operation:"partition",collection:"old"};
  const {open,el}=laser(op=>{
    if(op==="status"){
      const running=!polling;polling=true;
      return {...job,running,result:running?null:split("old")};
    }
  });
  await open();
  assert.equal(el("history").value,"old");
  assert.match(el("badge").textContent,/old/);
});
test("同任务重开后，不显示前一次的激光点状态",async()=>{
  let finish;
  const {open,el,context}=laser(op=>op==="history"?new Promise(done=>{finish=done;}):null);
  const loading=open();
  context.taskTicket++;
  finish({collections:sets,issues:[]});
  await loading;
  assert.equal(el("dialog").open,false);
  assert.equal(el("badge").textContent,"");
});
test("损坏的历史记录提示不会被默认取点说明抹掉",async()=>{
  const {open,el}=laser(op=>op==="history"?{collections:[],issues:["估算记录无法核对"]}:null);
  await open();
  assert.match(el("status").textContent,/估算记录无法核对/);
});
test("打开另一个点集失败时，选择框继续标明实际展示的点集",async()=>{
  const {open,el}=laser((op,data)=>{if(op==="view"&&data.collection==="old")throw Error("数据缺失");});
  await open();
  el("history").value="old";el("history").onchange({target:el("history")});
  await new Promise(setImmediate);
  assert.equal(el("history").value,"new");
  assert.match(el("badge").textContent,/new/);
});
test("点击显示全部时取消未返回的轨道定位，包括延迟报错",async()=>{
  for(const failed of [true,false]){
    let finish;
    const {open,el}=laser((op,data)=>{
      if(op==="view"&&data.orbit)return new Promise((resolve,reject)=>{
        finish=()=>failed?reject(Error("旧轨报错")):resolve({total:5,points:[]});
      });
    });
    await open();
    const focus=el("orbits").children[0].onclick();
    el("all").onclick();
    finish();await focus;
    assert.doesNotMatch(el("status").textContent,/旧轨报错|第 1 轨/);
  }
});
const estimate={kind:"pgda80",options:{kind:"pgda80"},budget_ok:true,reviewed:"r"};
test("取消整包确认后不再允许直接重试获取",async()=>{
  const {open,el}=laser(op=>op==="history"?{collections:[],issues:[],estimate}:
    op==="acquire"?{running:false,error:"已停止"}:null);
  await open();
  el("accept").checked=true;el("form").oninput({target:el("accept")});
  await el("acquire").onclick();
  assert.equal(el("retry").hidden,false);
  el("accept").checked=false;el("form").oninput({target:el("accept")});
  assert.equal(el("retry").hidden,true);
});
test("取点状态读取中断后重试仅重读进度，不能再次提交获取",async()=>{
  let sent=0,polls=0;
  const {open,el}=laser(op=>{
    if(op==="history")return {collections:[],issues:[],estimate};
    if(op==="acquire"){sent++;return {id:"pending",running:true};}
    if(op==="status"&&sent){polls++;throw Error("状态读取中断");}
  });
  await open();
  el("accept").checked=true;el("form").oninput({target:el("accept")});
  await el("acquire").onclick();
  await el("retry").onclick();
  await el("acquire").onclick();
  assert.equal(sent,1);
  assert.equal(polls,3);
});

const tick=()=>new Promise(setImmediate);
function change(el,k,value){
  const target=el(k);
  target[typeof value==="boolean"?"checked":"value"]=value;
  el("form").oninput({target});
}
const submit=async form=>{form.onsubmit({preventDefault(){}});await tick();};
test("点表或索引的路径不能在估算时被改写为其他文件",async()=>{
  const paths={path:"/测高 50% '甲'/光斑.csv ",nrb:"/lro.nrb  ",index:"/index.tab "},sent=[];
  const {open,el}=laser((op,body)=>{
    if(op==="history")return {collections:[],issues:[]};
    if(op==="estimate"){sent.push(body);throw Error("请核对文件格式");}
  });
  await open();change(el,"kind","csv");
  for(const [key,path] of Object.entries(paths))change(el,key,path);
  await submit(el("form"));
  assert.equal(sent.length,1);
  for(const [key,path] of Object.entries(paths)){
    assert.equal(sent[0][key],path);assert.equal(el(key).value,path);
  }
});
test("离线导入不抹掉在线预算和余量，CSV、XYZI 文件及人工声明各自保留",async()=>{
  const sent=[];
  const {open,el}=laser((op,data)=>{
    if(op==="history")return {collections:[],issues:[]};
    if(op==="estimate"){
      sent.push(data);
      return {running:false,result:{kind:data.kind,options:data,budget_ok:true,reviewed:"new",
        local_bytes:data.path?50:null,download:0,orbit_bytes:data.online_orbits?37e6:0,cached:1,total:2}};
    }
  });
  await open();
  const edit=(k,v)=>change(el,k,v);
  edit("kind","ode");edit("margin","200");edit("budget","1");
  edit("kind","csv");edit("path","/local.csv");edit("frame","MOON_ME");edit("unflagged",true);
  edit("nrb","/lro.nrb");edit("index","/rdrindex.tab");
  await submit(el("form"));
  assert.equal(sent[0].online_orbits,false);
  assert.equal(sent[0].max_bytes,0);
  assert.equal(sent[0].allow_unflagged,true);
  assert.equal(sent[0].nrb,"/lro.nrb");
  edit("kind","xyzi");assert.equal(el("path").value,"");
  edit("path","/local.xyzi");await submit(el("form"));
  assert.equal(sent[1].allow_unflagged,false);
  assert.equal(sent[1].frame,"unverified");
  edit("kind","ode");await submit(el("form"));
  assert.equal(sent[2].max_bytes,1e6);
  assert.equal(sent[2].margin_m,200);
  assert.equal(sent[2].path+sent[2].index+sent[2].nrb,"");
  edit("kind","csv");
  assert.equal(el("path").value,"/local.csv");
  assert.equal(el("frame").value,"MOON_ME");
  assert.equal(el("unflagged").checked,true);
  assert.equal(el("index").value,"/rdrindex.tab");
  assert.equal(el("estimated").hidden,true);
  assert.doesNotMatch(el("status").textContent,/估算完成/);
  edit("kind","xyzi");assert.equal(el("path").value,"/local.xyzi");
});
test("本地来源切换后不能重试裁剪上一份冻结点集",async()=>{
  const calls=[];
  const source={revision:2,buffer_m:0,items:["A","B"].map(id=>({
    origin:id,collection:id,reviewed:"v"+id,task_name:id,name:"来源 "+id}))};
  const {open,el}=laser((op,body)=>{
    if(op==="history")return {collections:[],issues:[]};
    if(op==="find-local")return {running:false,result:source};
    if(op==="reuse"){calls.push(body.origin);return {running:false,error:"找不到来源"};}
  });
  await open();el("local-source").selectedIndex=0;
  el("find-local").onclick();await tick();
  el("reuse").onclick();await tick();
  assert.equal(el("retry").hidden,false);
  el("local-source").selectedIndex=1;
  el("local-source").onchange();
  assert.match(el("local-info").textContent,/来源 B/);
  assert.equal(el("retry").hidden,true);
  await el("retry").onclick();
  el("reuse").onclick();await tick();
  assert.deepEqual(calls,["A","B"]);
});
async function editable(){
  const preview={...split("new"),options:{manual:{},check:20,tune:10,seed:42},
    groups:[[1,"control",2,2],[2,"check",1,1],[3,"tune",2,2]]};
  const calls=[];
  let resolve;
  const {open,el}=laser((op,data)=>{
    if(op==="view")return data.orbit?(data.orbit===2?new Promise(done=>{resolve=done;}):{points:[],total:2}):
      {...view("new"),frozen:null};
    if(op==="partition"||op==="freeze"){
      calls.push({op,manual:{...data.options.manual}});
      return calls.length===1?{running:false,result:preview}:{running:false,error:"请重新分组"};
    }
  });
  await open();await submit(el("settings"));await el("orbits").children[0].onclick();
  el("consent").checked=true;el("consent").onchange();
  return {calls,el,finish:()=>resolve({points:[],total:1})};
}
const comparisonPreview={collection:"new",reviewed:"cmp",options:{comparison_only:true},
  groups:[[1,"tune",2,3],[2,"tune",0,1],[3,"tune",0,1]],
  summary:{control:{orbits:0},tune:{orbits:3,core:2},check:{orbits:0},omit:{orbits:0}}};
const ungrouped=()=>({...view("new"),frozen:null});
test("未核实框架和区内缺轨号时说明改法，不会启动对照分组",async()=>{
  for(const meta of [{frame:"unverified"},{stats:{core:2,core_orbits:0,orbits:1}}]){
    let started=false;
    const {open,el}=laser(op=>{
      if(op==="view")return {...ungrouped(),meta:{...sets[0],...meta}};
      if(op==="partition")started=true;
    });
    await open();
    assert.equal(el("compare").disabled,true);
    await el("compare").onclick();
    assert.equal(started,false);
    if(meta.frame)assert.match(el("compare-note").textContent,/坐标框架.*重新导入/);
    else assert.match(el("summary").children[0].textContent,/没有带轨号/);
  }
});
const words=element=>typeof element==="string"?element:element.textContent+element.children.map(words).join("");
test("对照只能预览，确认冻结使用同一版本。纯缓冲轨和跨界缓冲点分别计数",async()=>{
  const requests=[];
  const {open,el}=laser((op,data)=>{
    if(op==="view")return data.orbit?{points:[],total:3}:ungrouped();
    if(op==="partition"||op==="freeze"){
      requests.push({op,...data});
      return {running:false,result:op==="freeze"?{...comparisonPreview,created:"done"}:comparisonPreview};
    }
  });
  await open();await el("compare").onclick();
  assert.equal(requests.length,1);
  assert.deepEqual({...requests[0].options},{comparison_only:true});
  assert.equal(el("consent").checked,false);
  assert.equal(el("freeze").disabled,true);
  assert.match(words(el("summary")),/区内高程对照1 轨 · 2 点纯缓冲轨2 轨 · 2 点跨界轨的缓冲点1 点/);
  await el("orbits").children[0].onclick();
  assert.equal(el("manual").hidden,true);
  el("role").value="control";el("assign").onclick();el("freeze").onclick();
  await submit(el("settings"));
  assert.equal(requests.length,1);
  el("consent").checked=true;el("consent").onchange();el("freeze").onclick();await tick();
  assert.equal(requests[1].reviewed,"cmp");
  assert.equal(requests[1].op,"freeze");
  assert.deepEqual({...requests[1].options},{comparison_only:true});
  assert.equal(el("lock").hidden,true);
  assert.match(el("status").textContent,/DEM 高程检验/);
});
test("对照快捷键不会丢掉人工排除或仍未提交的用途",async()=>{
  const edit=await editable();
  edit.el("role").value="omit";edit.el("role").onchange();
  await edit.el("compare").onclick();
  assert.equal(edit.calls.length,1);
  assert.match(edit.el("status").textContent,/人工指定/);
  assert.equal(edit.el("role").value,"omit");
  let calls=0;
  const {open,el}=laser((op,data)=>{
    if(op==="view")return ungrouped();
    if(op==="partition"){
      calls++;return {running:false,result:{...split(data.collection),options:{manual:{1:"omit"}},
        groups:[[1,"omit",3,3],[2,"control",2,2]],summary:{...split("new").summary,omit:{orbits:1}}}};
    }
  });
  await open();await submit(el("settings"));
  el("consent").checked=true;el("consent").onchange();
  await el("compare").onclick();
  assert.equal(calls,1);assert.equal(el("consent").checked,false);
  assert.match(words(el("orbits")),/手动/);
});
test("普通分组按旧冻结行统计区内轨数，不修改历史轨道总数",async()=>{
  const saved={...split("new"),created:"yesterday",groups:[[1,"control",2,3],[2,"control",0,1],[3,"control",0,1]],
    summary:{...split("new").summary,control:{orbits:3,core:2}}};
  const {open,el}=laser(op=>op==="view"?{...view("new"),frozen:saved}:null);
  await open();
  assert.match(words(el("summary")),/区内高程控制1 轨 · 2 点/);
  assert.match(words(el("summary")),/纯缓冲轨2 轨 · 2 点/);
  assert.equal(saved.summary.control.orbits,3);
  assert.equal(el("settings").hidden,true);
});
test("对照预览断线后，普通分组不能接收错用的回执，重试不重复提交",async()=>{
  let calls=0,failed=false;
  const {open,el}=laser(op=>{
    if(op==="view")return ungrouped();
    if(op==="partition"){calls++;return {id:"a",running:true};}
    if(op==="status"&&calls){
      if(!failed){failed=true;throw Error("断线");}
      return {id:"a",running:false,result:comparisonPreview};
    }
  });
  await open();await el("compare").onclick();
  assert.equal(el("retry").hidden,false);
  await submit(el("settings"));
  assert.match(el("status").textContent,/原预览/);
  assert.equal(el("regular").hidden,false);
  await el("retry").onclick();
  assert.equal(el("regular").hidden,true);assert.equal(calls,1);
  assert.equal(el("consent").checked,false);
});
test("变更用途须先重算，重算失败不会把未通过的人工调整带入下次预览",async()=>{
  const {calls,el}=await editable();
  el("role").value="omit";el("role").onchange?.();
  el("find").value="1";el("find").oninput();
  assert.equal(el("role").value,"omit");
  assert.equal(el("freeze").disabled,true);
  assert.equal(el("consent").checked,false);
  el("freeze").onclick();await submit(el("settings"));
  assert.equal(calls.length,1);
  el("assign").onclick();await tick();
  assert.deepEqual(calls.at(-1),{op:"partition",manual:{1:"omit"}});
  assert.match(el("status").textContent,/重新分组/);
  el("all").onclick();
  assert.equal(el("retry").hidden,true);
  await submit(el("settings"));
  assert.deepEqual(calls.at(-1),{op:"partition",manual:{}});
});
test("定位下一轨和更换轨号筛选时不能修改旧轨，延迟响应不能使已筛掉的轨道重新出现",async()=>{
  const {calls,el,finish}=await editable();
  const selecting=el("orbits").children[1].onclick();
  assert.equal(el("manual").hidden,true);
  el("assign").onclick();await tick();
  assert.equal(calls.length,1);
  el("find").value="3";el("find").oninput();
  finish();await selecting;
  assert.equal(el("manual").hidden,true);
  assert.doesNotMatch(el("status").textContent,/正在定位/);
  assert.equal(el("orbits").children.length,1);
  await el("orbits").children[0].onclick();
  assert.equal(el("manual").hidden,false);
  el("find").value="99";el("find").oninput();
  assert.equal(el("manual").hidden,true);
  assert.match(el("remaining").textContent,/没有匹配/);
});
test("已请求停止时继续读进度，慢一拍的后台状态不能再开启停止按钮",async()=>{
  let wake,started=false,complete=false,stops=0;
  const {open,el,context}=laser(op=>{
    if(op==="history")return {collections:[],issues:[],estimate};
    if(op==="stop"){stops++;return {id:"a",running:true};}
    if(op==="acquire"||op==="status"&&started){
      started=true;
      return {id:"a",running:!complete,stage:"下载中",error:complete?"已停止":undefined};
    }
  });
  context.setTimeout=fn=>{wake=fn;};
  await open();change(el,"accept",true);
  const job=el("acquire").onclick();await tick();await el("stop").onclick();
  wake();await tick();
  assert.equal(el("stop").disabled,true);
  assert.match(el("status").textContent,/正在停止/);
  await el("stop").onclick();assert.equal(stops,1);
  complete=true;wake();await job;
  assert.equal(el("retry").hidden,false);
  assert.equal(el("stop").hidden,true);
});
test("查找本机点集期间重开，新的缓冲距离不能搭配上次取点估算",async()=>{
  let started=false,acquired=false;
  const old={kind:"ode",options:{kind:"ode",buffer_m:0,margin_m:150,online_orbits:true},budget_ok:true,reviewed:"old"};
  const {open,el}=laser(op=>{
    if(op==="history")return {collections:[],issues:[],estimate:old};
    if(op==="status"){
      const running=!started;started=true;
      return {running,id:"job",operation:"find-local",result:{revision:2,buffer_m:2000,items:[]}};
    }
    if(op==="acquire"){acquired=true;return {running:false,error:"错误的范围"};}
  });
  await open();
  assert.equal(el("buffer").value,2000);
  assert.equal(el("estimated").hidden,true);
  await el("acquire").onclick();
  assert.equal(acquired,false);
});
test("读进度中断后才收到停止失败，恢复原作业后仍能再次停止",async()=>{
  let wake,failStop,started=false,ended=false;
  const {open,el,context}=laser(op=>{
    if(op==="history")return {collections:[],issues:[],estimate};
    if(op==="stop")return new Promise((_,reject)=>{failStop=()=>reject(Error("停止失败"));});
    if(op==="acquire"){started=true;return {id:"a",running:true,stage:"取点"};}
    if(op==="status"&&started){
      if(!ended)throw Error("进度读取中断");
      return {id:"a",running:false,error:"已结束"};
    }
  });
  context.setTimeout=fn=>{wake=fn;};
  await open();change(el,"accept",true);
  const job=el("acquire").onclick();await tick();
  const stop=el("stop").onclick();wake();await job;
  failStop();await stop;
  const retry=el("retry").onclick();await tick();
  assert.equal(el("stop").disabled,false);
  assert.doesNotMatch(el("status").textContent,/正在停止/);
  ended=true;wake();await retry;
});
test("导出 CSV 表头不发请求，切换在线轨号索引不带本地路径或绕过预算",async()=>{
  const sent=[];
  const {open,el,context}=laser((op,data)=>{
    if(op==="history")return {collections:[],issues:[]};
    if(op==="status")return {running:false};
    sent.push(data);
    return {running:false,result:{kind:data.kind,options:data,budget_ok:false,local_bytes:50,orbit_bytes:37e6}};
  });
  let csv,filename,revoked;
  context.Blob=Blob;
  context.URL={createObjectURL:b=>{csv=b;return "blob:csv";},revokeObjectURL:url=>{revoked=url;}};
  context.document={body:{append(a){a.click=()=>{filename=a.download;};a.remove=()=>{};}}};
  await open();change(el,"kind","csv");el("template").onclick();
  assert.equal(filename,"LOLA-points.csv");
  assert.match(await csv.text(),/^point_id,longitude,latitude,height_m,orbit,utc,channel,quality,.*sigma_xy_m\n$/);
  assert.equal(revoked,"blob:csv");
  assert.equal(sent.length,0);
  change(el,"path","/data.csv");change(el,"nrb","/orbits.nrb");change(el,"index","/index.tab");
  change(el,"online",true);change(el,"budget","2");
  assert.equal(el("index-files").hidden,true);
  await submit(el("form"));
  assert.equal(sent[0].nrb+sent[0].index,"");
  assert.equal(sent[0].max_bytes,2e6);
  assert.equal(el("acquire").disabled,true);
  await el("acquire").onclick();
  assert.equal(sent.length,1);
  change(el,"online",false);
  assert.equal(el("index-files").hidden,false);
  assert.equal(el("nrb").value,"/orbits.nrb");
  assert.equal(el("index").value,"/index.tab");
});
test("切换任务后旧估算的成功或错误响应不能覆盖新窗口、开启获取或重试",async()=>{
  for(const error of [true,false]){
    let finish;
    const {open,el,context}=laser(op=>{
      if(op==="history")return {collections:[],issues:[]};
      if(op==="estimate")return new Promise((done,reject)=>{
        finish=()=>error?reject(Error("旧任务错误")):done({running:false,result:estimate});
      });
    });
    await open();change(el,"kind","ode");await submit(el("form"));
    el("dialog").close();el("dialog").onclose();
    context.taskTicket++;context.current={id:"second",revision:1,region:null};
    await open();const status=el("status").textContent;
    finish();await tick();
    assert.equal(el("dialog").open,true);
    assert.equal(el("estimated").hidden,true);
    assert.equal(el("retry").hidden,true);
    assert.equal(el("status").textContent,status);
  }
});
