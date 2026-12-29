"use strict";
// Command controls only. No real application, detection, file or network access.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm"),test=require("node:test");
class Element{
  constructor(tag,text=""){
    this.tag=tag;this.textContent=text;this.value="";this.children=[];this.dataset={};
    this.firstChild={textContent:text};
    this.classList={toggle(){},add(){},remove(){}};
  }
  setAttribute(k,v){this[k]=v;}
  set value(v){this._value=String(v);}
  get value(){return this._value;}
  removeAttribute(k){delete this[k];}
  append(...children){this.children.push(...children);}
  replaceChildren(...children){this.children=children;}
  addEventListener(){}
  close(){this.open=false;}
  showModal(){this.open=true;}
  focus(){}
  checkValidity(){return true;}
  cloneNode(){return new Element(this.tag);}
  querySelector(q){return this.querySelectorAll(q)[0]||new Element("div");}
  querySelectorAll(q){
    const data=q.match(/^\[data-([a-z]+)(?:="([^"]*)")?\]$/);
    return this.children.flatMap(n=>{
      if(!n?.tag)return [];
      const hit=data?data[1] in n.dataset&&(!data[2]||n.dataset[data[1]]===data[2]):n.tag===q;
      return hit?[n]:n.querySelectorAll(q);
    });
  }
}
function fixture(){
  const els=new Map(),ticks=new Map(),loads=[],window={createPipelineEditor:({getInputs})=>({
    hide(){},history(){},close(){},visible:()=>false,reset(){},unsaved:()=>false,
    refreshAvailable(){window.available=getInputs();},
    appendHint:()=>"",canAppend:()=>true,append:(def,params)=>{window.step={def,params};}
  })};
  const node=(...args)=>new Element(...args);
  function $(id){if(!els.has(id))els.set(id,node(id));return els.get(id);}
  const el=id=>$("cmd-"+id);
  $("workspace").dataset.view="commands-panel";
  const context=vm.createContext({$,window,node,Blob,confirm:()=>true,current:{id:"task"},taskTicket:1,
    catalogPage:{total:0},catalogConditions:{sensor:"old"},humanBytes:n=>n+" B",
    clearTimeout:fn=>ticks.delete(fn),setTimeout:(fn,delay)=>{ticks.set(fn,delay);return fn;},
    loadCatalog:async()=>loads.push(context.current.id),api:async()=>{throw Error("unexpected request");}});
  const script=name=>fs.readFileSync("planetary_workbench/web/"+name+".js","utf8");
  context.TextDecoder=TextDecoder;
  const shared=script("app");
  vm.runInContext(shared.slice(shared.indexOf("async function readJsonFile("),shared.indexOf("function node(")),context);
  vm.runInContext(script("custom"),context);
  // Access the same handlers as the browser without exposing test hooks in the application.
  const code=script("commands");
  vm.runInContext(code.slice(0,code.lastIndexOf("})();"))+`
    task=current.id;selected="crop";
    window.test={custom,runAction,refreshHistory,controls,select,setEngine,tab,clearDetail,readParams,setInputs,submit,
      catalog(rows){items=rows;},
      switchOwner(id){task=current.id=id;},
      history(){showHistory=true;},
      draw(list){runs=list;drawHistory();},
      sources(ids,images,batches){
        definition={name:"matchcrater",runnable:true,parameters:[]};
        setInputs(images.map(id=>({id,path:"/"+id+".tif"})));
        const dir=node("input");dir.parentNode=node("div");
        controls.set("CSV_DIR",{input:dir});
        controls.set("IMAGES",{ids,p:{max_items:12},render(){}});
        const source=detectionChoices({option_details:batches},["first"]);
        controls.set("DETECTIONS",source);source.sync();
        return source;
      }
    };
  })();`,context);
  el("filters").parentElement=el("list").parentElement=new Element("div");
  context.document={activeElement:null};
  return {$,el,window,context,ticks,loads,...window.test};
}
test("仅可运行无匹配时可查看同一来源的说明，重置筛选保留来源和焦点",()=>{
  const {catalog,el,setEngine,context}=fixture();
  const rows=[{name:"crop",engine:"ISIS"},{name:"gdalwarp",engine:"GDAL"},{name:"gdalinfo",engine:"GDAL"}];
  context.api=async()=>({name:"gdalwarp",engine:"GDAL",runnable:false,parameters:[]});
  for(const name of ["search","runnable"])el(name).focus=()=>{context.document.activeElement=el(name);};
  catalog(rows);setEngine("GDAL");
  el("runnable").checked=true;el("search").value="warp";el("runnable").onchange();
  assert.match(el("list").children[0].textContent,/仅供查阅/);
  el("list").children[1].onclick();
  assert.equal(el("search").value,"warp");assert.equal(el("runnable").checked,false);
  assert.equal(context.document.activeElement,el("runnable"));
  assert.deepEqual(el("list").children.map(i=>i.dataset.command),["gdalwarp"]);
  el("search").value="不存在";el("search").oninput();
  assert.match(el("list").children[0].textContent,/没有匹配/);
  el("list").children[1].onclick();
  assert.equal(context.document.activeElement,el("search"));
  assert.deepEqual(el("list").children.map(i=>i.dataset.command),["gdalwarp","gdalinfo"]);
});
test("外部程序定义导入保留原运行方式，编辑与移除提交同一已核对版本",async()=>{
  const {custom,el,context}=fixture();
  const spec={id:"calc",program:"/tools/数据.py",python:"",title:"已有可执行脚本",parameters:[]};
  const json=el("custom-json");
  json.files=[{size:200,arrayBuffer:async()=>Buffer.from(JSON.stringify(spec))}];
  await json.onchange();
  assert.equal(el("custom-kind").value,"executable");
  const head=new Element("div"),sent=[];
  context.api=async(path,method,payload)=>{sent.push(payload);throw Error("已更新");};
  custom.actions(head,{spec,name:"custom_calc",definition_revision:"seen",title:spec.title});
  head.children.find(x=>x.textContent==="编辑程序").onclick();
  assert.equal(el("custom-name").readOnly,true);
  await el("custom-form").onsubmit({preventDefault(){}});
  assert.equal(sent[0].expected_revision,"seen");
  assert.equal(el("custom-error").textContent,"已更新");
  el("custom-close").onclick();
  await head.children.find(x=>x.textContent==="移除").onclick();
  assert.equal(sent[1].expected_revision,"seen");
});
test("自定义定义及命令参数逐字保留本机路径，路径不存入参数预设",async()=>{
  const {el,context,custom,controls,select,readParams}=fixture();
  const spec={id:"tools",title:"路径核对",program:"/工具/run.py ",python:"/解释器 ",prefix:"/环境 ",parameters:[]};
  let saved;
  custom.prepare(spec,()=>{});
  context.api=async(path,method,body)=>{saved=body.spec;throw Error("只核对路径");};
  await el("custom-form").onsubmit({preventDefault(){}});
  for(const k of ["program","python","prefix"])assert.equal(saved[k],spec[k]);
  custom.close();
  context.api=async()=>({name:"custom_tools",title:spec.title,runnable:true,engine:"custom",spec,
    argv_prefix:[spec.program],parameters:[{name:"AUX",mode:"file",type:"filename"},
    {name:"CSV_DIR",mode:"directory",type:"filename"},{name:"NOTE",mode:"value",type:"string"}]});
  await select("custom_tools");
  for(const key of ["AUX","CSV_DIR"]){
    const field=controls.get(key).input;
    assert.equal(field.dataset.localPath,"true");field.value="/输入/"+key+" ";
  }
  controls.get("NOTE").input.value=" 普通说明 ";
  assert.deepEqual({...readParams()},{AUX:"/输入/AUX ",CSV_DIR:"/输入/CSV_DIR ",NOTE:"普通说明"});
  assert.deepEqual({...readParams(true)},{NOTE:"普通说明"});
});
test("合并检测批次保留手动调整过的影像顺序",()=>{
  const {sources}=fixture(),ids=["b","a"];
  const source=sources(ids,["a","b","c"],[
    {value:"first",images:["a","b"]},{value:"second",images:["c"]}
  ]);
  const box=source.input.querySelectorAll("input")[1];
  box.checked=true;box.onchange();
  assert.deepEqual(ids,["b","a","c"]);
  box.checked=false;box.onchange();
  assert.deepEqual(ids,["b","a"]);
});
test("检测批次的原图已全部移除时明确提示，避免继续提交",()=>{
  const {sources}=fixture();
  const source=sources([],[],[{value:"first",images:["a","b"]}]);
  assert.match(source.issue,/已移除|已从本任务移除/);
});
test("历史保留故障检测记录，仅为影像编号能一一对应的记录提供匹配入口",()=>{
  const {draw,el}=fixture();
  const row={name:"yolo_crater",status:"succeeded",params:{IMAGES:["a"],OUTPUT:"a"},detections:[{id:"a"}]};
  draw([{...row,id:"1",params:{}},{...row,id:"2",detections:[null]},{...row,id:"3"}]);
  const cards=el("history").children;
  assert.deepEqual(cards.map(x=>x.querySelectorAll("button").some(b=>b.textContent==="用于撞击坑匹配")),[false,false,true]);
});
test("缺失的检测表不再被用于匹配，同批未变的检测表仍然可用",()=>{
  const {draw,el,context}=fixture(),row={name:"yolo_crater",status:"succeeded",
    params:{IMAGES:["a","b"],OUTPUT:"a"},detections:[{id:"a",csv:"a.csv"},{id:"b",csv:"b.csv"}]};
  context.humanBytes=n=>n+" B";
  const a={name:"a.csv",size:128},b={name:"b.csv",size:128,issue:"文件缺失"};
  draw([{...row,id:"1",outputs:[a,b]},{...row,id:"2",outputs:[{...a,issue:"文件已变化"},b]},
        {...row,id:"3",outputs:[a,b],directory_issue:"目录缺失"}]);
  const [first,empty,lost]=el("history").children;
  const shortcut=card=>card.querySelectorAll("button").find(b=>b.textContent.includes("用于撞击坑匹配"));
  assert.match(shortcut(first).textContent,/1 景可用/);
  assert.ok(!shortcut(empty)&&!shortcut(lost));
  assert.ok(first.querySelectorAll("p").some(v=>v.textContent.includes("重新检测")));
});
test("打开预设立即保存也要等候列表并确认覆盖，取消后原值保留",async()=>{
  const {context,el,controls}=fixture(),sent=[],prompts=[];
  controls.set("NLINES",{p:{mode:"value",name:"NLINES"},input:Object.assign(new Element("input"),{value:"12"})});
  let resolve;
  context.api=async(path,method,payload)=>{
    if(!method)return new Promise(done=>{resolve=done;});
    sent.push(payload);return [];
  };
  context.confirm=text=>{prompts.push(text);return false;};
  const loading=el("presets").onclick();
  el("preset-name").value="同名";
  const save=el("preset-save").onclick();
  resolve([{name:"crop",title:"同名",params:{NLINES:"20"}}]);
  await Promise.all([save,loading]);
  assert.equal(sent.length,0);
  assert.match(prompts[0],/覆盖/);
  el("preset-name").value="新建";
  await el("preset-save").onclick();
  assert.equal(sent[0].title,"新建");
  assert.equal(sent[0].expected_params,null);
});
test("应用部分参数保留其它值，空文件、坏编码及换文件后的迟到读取不能写入",async()=>{
  const {context,el,controls}=fixture(),sent=[];
  for(const name of ["SAMPLES","LINES"]){
    controls.set(name,{p:{mode:"value",name},input:Object.assign(new Element("input"),{value:"80"})});
  }
  const preset={name:"crop",title:"只改行数",params:{LINES:"56"}};
  context.api=async(path,method,payload)=>{if(method)sent.push(payload);return [preset];};
  await el("presets").onclick();
  await el("preset-list").querySelectorAll("button").find(b=>b.textContent==="应用").onclick();
  assert.equal(controls.get("SAMPLES").input.value,"80");
  assert.equal(controls.get("LINES").input.value,"56");
  await el("presets").onclick();
  for(const [data,expected] of [[Buffer.from([0x81]),/UTF-8/],[Buffer.from("{"),/无法解析 JSON/],
       [Buffer.from(JSON.stringify({...preset,params:{}})),/没有参数/]]){
    el("preset-file").files=[{size:data.length,arrayBuffer:async()=>data}];
    await el("preset-import").onclick();
    assert.match(el("preset-error").textContent,expected);
  }
  let resolve;
  el("preset-file").files=[{size:100,arrayBuffer:()=>new Promise(done=>{resolve=done;})}];
  const pending=el("preset-import").onclick();
  el("preset-file").files=[];
  resolve(Buffer.from(JSON.stringify({...preset,title:"不应导入"})));await pending;
  assert.equal(sent.length,0);
});
test("关闭并重开预设窗口后，旧窗口的 JSON 读取完成也不能写入",async()=>{
  const {el,context}=fixture(),sent=[];
  let resolve;
  context.api=async(path,method,payload)=>{if(method)sent.push(payload);return [];};
  await el("presets").onclick();
  el("preset-file").files=[{size:100,arrayBuffer:()=>new Promise(done=>{resolve=done;})}];
  const importing=el("preset-import").onclick();
  el("preset-close").onclick();
  await el("presets").onclick();
  resolve(Buffer.from(JSON.stringify({name:"crop",title:"旧窗口",params:{}})));
  await importing;
  assert.equal(sent.length,0);
});
test("输出登记中切到本地输入仍刷新，同任务重开和切换任务不接收旧请求",async()=>{
  for(const scenario of ["input","other","reopen"]){
    const {$,window,context,loads,runAction}=fixture();
    let resolve;
    context.api=()=>new Promise(done=>{resolve=done;});
    const action=runAction({id:"job"},"register","out.tif");
    $("workspace").dataset.view="input-panel";
    window.commandsUI.close();
    if(scenario!=="input")context.taskTicket++;
    if(scenario==="other")context.current={id:"other"};
    resolve({message:"已登记"});await action;
    assert.deepEqual(loads,scenario==="input"?["task"]:[]);
    assert.equal($("workspace").dataset.view,"input-panel");
  }
});
test("命令和流程按当前登记状态定位成果，已移除可手动登记，失效和失败项无入口",async()=>{
  const {$,context,el,window,history,refreshHistory,loads}=fixture();
  const file={name:"image.cub",size:1,path:"/测试目录/run/image.cub",importable:true,registered:true,product_id:"x"};
  const run={id:"one",name:"crop",task_id:"task",status:"succeeded",outputs:[file],auto_register:{added:1,message:"已自动登记 1 项"}};
  const flow={...run,id:"two",engine:"pipeline",recipe:{steps:[{name:"crop"}]},input_names:["a"],step_names:["crop"],
    outputs:[{...file,step_no:1,registered:false,product_id:undefined}]};
  const calls=[];
  context.api=async(path,method)=>{
    calls.push({path,method});
    return path.endsWith("/history")?[{...run},flow,{...run,id:"bad",outputs:[{...file,issue:"已变化"}]},
      {...run,id:"failed",status:"failed"},{...run,id:"missing",directory_issue:"无法打开"}]:
      {inputs:[{id:"x",path:file.path,selected:false},{id:"orig",path:"/input.cub",selected:true}]};
  };
  history();await refreshHistory();
  assert.deepEqual(loads,["task"]);
  assert.deepEqual(Array.from(window.available,r=>[r.id,r.selected]),[["orig",true],["x",false]]);
  const actions=card=>card.querySelectorAll("button").filter(b=>b.textContent.includes("本地输入"));
  assert.deepEqual(el("history").children.map(c=>actions(c).map(b=>b.textContent)),
    [["已登记 · 在本地输入查看"],["登记到本地输入"],[],[],[]]);
  assert(el("history").children[1].querySelectorAll("p").some(p=>p.textContent.includes("当前关联已变化")));
  context.catalogPage.total=2;
  const [stale]=actions(el("history").children[0]);
  await refreshHistory();
  assert.equal(calls.length,3);
  assert(calls.every(c=>!c.method));
  const views=[];
  window.workbenchView={show:id=>views.push(id)};
  $("catalog-search-form").requestSubmit=()=>views.push($("catalog-search").value);
  stale.onclick();
  assert.equal(views.length,0,"过期按钮不可跨刷新跳转");
  const [locate]=actions(el("history").children[0]);
  locate.onclick();
  assert.deepEqual(views,["input-panel",file.path]);
  assert.equal(Object.keys(context.catalogConditions).length,0);
  context.current.id="another";
  locate.onclick();
  assert.equal(views.length,2);
});
test("从队列打开时命令输入已更新，仅刷新滞后的本地目录页",async()=>{
  const {context,history,refreshHistory,loads,setInputs}=fixture();
  const out={name:"a.cub",size:1,path:"/results/a.cub",product_id:"out",importable:true,registered:true};
  setInputs([{id:"out",path:out.path,selected:false}]);
  const calls=[];
  context.api=async path=>{calls.push(path);return [{id:"job",name:"crop",status:"succeeded",outputs:[out]}];};
  history();await refreshHistory();
  assert.deepEqual(loads,["task"]);
  assert.deepEqual(calls,["tasks/task/commands/history"]);
});
test("命令已完成时独立跟踪自动登记，短暂中断后仍能核对，终态失败可手动补登",async()=>{
  const {el,context,refreshHistory,ticks,history}=fixture();
  const file={name:"out.cub",size:1,path:"/file/out.cub",importable:true,registered:false};
  const run={id:"one",name:"crop",status:"succeeded",outputs:[file],auto_register:{active:true}};
  context.api=async()=>[run];
  history();await refreshHistory();
  const manual=()=>el("history").querySelectorAll("button").find(b=>b.textContent==="登记到本地输入");
  assert(manual().disabled);
  assert.equal(el("active").textContent,"");
  assert(!el("history").querySelectorAll("button").some(b=>b.textContent==="停止"));
  assert.deepEqual([...ticks.values()],[1800]);
  el("browse").onclick();
  context.api=async()=>{throw Error("暂时不可用");};
  await [...ticks.keys()][0]();
  assert.deepEqual([...ticks.values()],[5000]);
  run.auto_register={active:false,failed:1,message:"自动登记失败"};
  context.api=async()=>[run];
  history();await [...ticks.keys()][0]();
  assert.equal(ticks.size,0);
  assert(!manual().disabled);
  assert.ok(el("history").querySelectorAll("p").some(p=>p.textContent.includes("自动登记失败")));
});
test("切换任务或更晚的移除记录不会被旧的自动登记目录响应覆盖",async()=>{
  for(const scenario of ["switch","removed"]){
    const {context,window,refreshHistory,history}=fixture(),catalog=deferred();
    const file={name:"result.tif",path:"/results/result.tif",size:1,registered:true,importable:true,product_id:"r"};
    const run={id:"1",name:"gdal",status:"succeeded",outputs:[file]};
    context.api=async path=>path.endsWith("/history")?[run]:catalog.promise;
    history();
    const pending=refreshHistory();
    await new Promise(done=>setImmediate(done));
    if(scenario==="switch")window.commandsUI.resetTask();
    else {file.registered=false;await refreshHistory();}
    catalog.resolve({inputs:[{id:"r",path:file.path}]});
    await pending;
    assert.equal(window.available,undefined);
  }
});
test("已移除的分支终图退出可用输入，保留原勾选，不发起登记",async()=>{
  const {context,window,el,history,refreshHistory,setInputs}=fixture();
  const original={id:"a",path:"/original.cub",selected:true};
  setInputs([original,{id:"b",path:"/run/crop.cub",selected:false}]);
  const out={name:"crop.cub",path:"/run/crop.cub",step_no:1,size:1,importable:true,
    final_image:true,registered:false,removed:true};
  const run={id:"job",name:"流程",status:"succeeded",engine:"pipeline",input_names:["original.cub"],
    recipe:{steps:[{name:"crop"},{name:"reduce"}]},step_names:["裁剪","缩小"],outputs:[out]};
  const calls=[];
  context.api=async (path,method)=>{
    calls.push([path,method]);
    return path.endsWith("/history")?[run]:{inputs:[original]};
  };
  history();await refreshHistory();
  assert.equal(calls.length,2);
  assert.ok(calls.every(([,method])=>!method));
  assert.deepEqual(Array.from(window.available,item=>[item.id,item.selected]),[["a",true]]);
  assert.ok(el("history").querySelectorAll("button").some(b=>b.textContent==="已移除 · 重新登记"));
  assert.ok(el("history").querySelectorAll("small").some(b=>b.textContent.includes("分支最终影像")));
});
test("残缺流程和命令记录不能遮住正常记录或触发无限重试",async()=>{
  const {context,el,ticks,history,refreshHistory,catalog}=fixture();
  context.humanBytes=n=>n+" B";
  catalog([{name:"crop",runnable:true}]);
  const base={name:"crop",status:"succeeded",created_at:"2026-12-25"};
  const file=(name,issue)=>({name,issue,importable:true,size:1});
  context.api=async()=>[{...base,id:"one",outputs:[file("a.cub"),file("b.cub","文件缺失")]},
    {...base,id:"bad1",engine:"pipeline"},{...base,id:"bad2",outputs:[null]},
    {...base,id:"bad3",argv:17},{...base,id:"two",outputs:[file("a.cub","文件已变化")]}];
  history();await refreshHistory();
  assert.equal(ticks.size,0);
  const cards=el("history").children;
  assert.equal(cards.length,5);
  for(const card of cards.slice(1,4)){
    assert.ok(card.querySelectorAll("p").some(v=>v.textContent.includes("记录不完整")));
    assert.ok(card.querySelectorAll("button").every(b=>b.disabled));
  }
  const registrations=card=>card.querySelectorAll("button").filter(b=>b.textContent==="登记到本地输入");
  assert.equal(registrations(cards[0]).length,1);
  assert.equal(registrations(cards[4]).length,0);
  assert.ok(cards[0].querySelectorAll("small").some(v=>v.textContent==="文件缺失"));
  assert.ok(cards[4].querySelectorAll("small").some(v=>v.textContent==="文件已变化"));
});
test("运行记录短暂失败会恢复，离开页面后停止重试",async()=>{
  const {context,el,window,ticks,history,refreshHistory}=fixture();
  history();
  context.api=async()=>{throw Error("读取中断");};
  await refreshHistory();
  assert.match(el("message").textContent,/重试/);
  assert.equal(ticks.size,1);
  context.api=async()=>[];
  await [...ticks.keys()][0]();
  assert.ok(el("message").hidden);
  context.api=async()=>{throw Error("再次中断");};
  await refreshHistory();
  window.commandsUI.close();
  assert.equal(ticks.size,0);
});

function deferred(){
  let resolve;
  const promise=new Promise(done=>{resolve=done;});
  return {promise,resolve};
}
const program=id=>({id,title:id,program:"/tools/"+id+".py",parameters:[]});
function chooseDefinition(el,bytes){
  const input=el("custom-json");
  input.files=[{size:100,arrayBuffer:()=>bytes}];
  return input.onchange();
}
test("连续选择两份程序定义只接受最后一份，改看分类、历史、命令或任务使旧读取失效",async()=>{
  for(const action of ["late","early","engine","history","detail","task"]){
    const {el,window,setEngine,tab,clearDetail}=fixture();
    const a=deferred(),b=deferred(),first=chooseDefinition(el,a.promise);
    const second=["late","early"].includes(action)?chooseDefinition(el,b.promise):null;
    if(action==="engine")setEngine("custom");
    if(action==="history")tab(true);
    if(action==="detail")clearDetail();
    if(action==="task")window.commandsUI.resetTask();
    if(action==="late"){b.resolve(Buffer.from(JSON.stringify(program("new"))));await second;}
    a.resolve(Buffer.from(JSON.stringify(program("old"))));await first;
    if(action==="early"){b.resolve(Buffer.from(JSON.stringify(program("new"))));await second;}
    assert.equal(el("custom-name").value,second?"new":"",action);
    assert.equal(!!el("custom-dialog").open,!!second,action);
  }
});
test("示例晚到保留输入，放弃确认可取消，流程登记脚本明确区分解释器和可执行程序",async()=>{
  const {custom,el,context,window}=fixture();
  const reply=deferred();
  context.api=()=>reply.promise;
  el("custom-add").onclick();
  const pending=el("custom-sgbm").onclick();
  el("custom-title").value="保留手打内容";
  reply.resolve(program("example"));await pending;
  assert.equal(el("custom-title").value,"保留手打内容");
  assert.equal(window.commandsUI.unsaved(),true);
  context.confirm=()=>false;
  el("custom-dialog").oncancel({preventDefault(){}});
  assert.ok(el("custom-dialog").open);
  context.confirm=()=>true;
  el("custom-close").onclick();
  assert.equal(window.commandsUI.unsaved(),false);
  custom.prepare(program("flow"),()=>{});
  assert.equal(el("custom-kind").value,"python");
  assert.equal(el("custom-python").required,true);
  assert.ok(el("custom-sgbm").hidden);
  custom.close();
  await chooseDefinition(el,Buffer.from(JSON.stringify({...program("native"),python:""})));
  assert.equal(el("custom-kind").value,"executable");
});
test("已有配置的布尔别名、带符号数值和特殊枚举经编辑保留，导入不替换同名程序",async()=>{
  const {el,context}=fixture(),sent=[];
  const spec={...program("calc"),parameters:[
    {name:"DEBUG",type:"boolean",flag:"--debug",preset:"YES"},
    {name:"LIMIT",type:"double",preset:"+2.",minimum:0},
    {name:"METHOD",type:"string",options:['["literal"]']},
    {name:"MODE",type:"string",options:["a,b","c"]}
  ]};
  await chooseDefinition(el,Buffer.from(JSON.stringify(spec)));
  context.api=async(path,method,body)=>{sent.push(body);throw Error("已有同名自定义程序");};
  await el("custom-form").onsubmit({preventDefault(){}});
  assert.equal(sent[0].replace,false);
  const args=sent[0].spec.parameters;
  assert.equal(args[0].preset,"true");
  assert.equal(args[1].preset,"2.0");assert.equal(args[1].minimum,0);
  assert.equal(JSON.stringify(args[2].options),JSON.stringify(spec.parameters[2].options));
  assert.equal(JSON.stringify(args[3].options),JSON.stringify(spec.parameters[3].options));
  assert.ok(el("custom-dialog").open);
  assert.equal(el("custom-name").value,"calc");
  assert.match(el("custom-error").textContent,/编辑程序/);
});
test("改选文件同步自动建议的类型、名称，保留显式填写的内容",()=>{
  const {el}=fixture(),program=el("custom-program");
  function pick(value){program.value=value;program.oninput();}
  el("custom-add").onclick();
  pick("/tools/first.py");
  assert.equal(el("custom-kind").value,"python");
  pick("/tools/second");
  assert.equal(el("custom-kind").value,"executable");
  assert.equal(el("custom-python").required,false);
  assert.equal(el("custom-title").value,"second");
  assert.equal(el("custom-name").value,"second");
  el("custom-title").value="用户名称";el("custom-title").oninput();
  el("custom-kind").onchange();
  pick("/tools/third.py");
  assert.equal(el("custom-kind").value,"executable");
  assert.equal(el("custom-title").value,"用户名称");
  assert.equal(el("custom-name").value,"third");
});
test("非法类型和隐藏参数不会被静默丢弃再保存",async()=>{
  const {el}=fixture();
  for(const field of [{type:"file",preset:"abc"},{type:"double",preset:"no"},{type:"double",preset:"+"},{type:"string",minimum:1}]){
    const spec={...program("calc"),parameters:[{name:"INPUT",...field}]};
    await chooseDefinition(el,Buffer.from(JSON.stringify(spec)));
    assert.ok(!el("custom-dialog").open);
    assert.match(el("message").textContent,/文件格式/);
  }
});
test("保存预设等待列表及回执时改名，保留较新的名称",async()=>{
  const {el,context,controls}=fixture(),list=deferred(),ack=deferred(),sent=[];
  controls.set("GAIN",{p:{name:"GAIN",mode:"value"},input:Object.assign(new Element("input"),{value:"2"})});
  context.api=async(path,method,body)=>{
    if(!method)return list.promise;
    sent.push(body);return ack.promise;
  };
  const loading=el("presets").onclick();
  el("preset-name").value="旧名";
  const first=el("preset-save").onclick();
  el("preset-name").value="新名";list.resolve([]);
  await loading;
  await new Promise(done=>setImmediate(done));
  assert.equal(sent.length,0);
  await first;
  const second=el("preset-save").onclick();
  await new Promise(done=>setImmediate(done));
  assert.equal(sent[0].title,"新名");
  el("preset-name").value="另一条";
  ack.resolve([{name:"crop",title:"新名",params:{GAIN:"2"}}]);await second;
  assert.equal(el("preset-name").value,"另一条");
  assert.equal(el("preset-list").querySelector("strong").textContent,"新名");
});
test("按程序和任务恢复调参，换脚本时不套用旧草稿或同名历史，流程带入当前参数",async()=>{
  const {el,context,select,window,controls,setInputs}=fixture();
  const def={name:"custom_calc",title:"计算",runnable:true,engine:"custom",spec:program("calc"),
    argv_prefix:["/tools/calc.py"],parameters:[{name:"GAIN",type:"double",mode:"value",preset:"2"},
      {name:"SOURCE",type:"filename",mode:"input",required:true},{name:"AUX",type:"filename",mode:"file"}]};
  const other={...def,name:"custom_other",spec:program("other"),argv_prefix:["/tools/other.py"]};
  context.api=async path=>path.endsWith("custom_calc")?def:other;
  setInputs([{id:"a",path:"/test/a.tif"}]);
  await select(def.name);
  controls.get("GAIN").input.value="7";
  controls.get("SOURCE").ids.push("a");controls.get("AUX").input.value="/test/a.txt";
  await select(other.name);
  assert.equal(controls.get("GAIN").input.value,"2");
  await select(def.name);
  assert.equal(controls.get("GAIN").input.value,"7");
  assert.equal(controls.get("AUX").input.value,"/test/a.txt");
  el("detail").querySelectorAll("button").find(b=>b.textContent==="加入流程").onclick();
  assert.equal(window.step.params.SOURCE,"a");
  assert.equal(window.step.params.GAIN,"7");
  assert.equal(window.step.params.AUX,"/test/a.txt");
  await select(other.name);def.argv_prefix=["/tools/changed.py"];
  await select(def.name);
  assert.equal(controls.get("GAIN").input.value,"2");
  assert.match(el("message").textContent,/定义已更改/);
  await select(def.name,{GAIN:"9"},"",{argv:["/tools/calc.py"]});
  assert.equal(controls.get("GAIN").input.value,"2");
  assert.match(el("message").textContent,/程序或解释器/);
  await select(def.name,{GAIN:"8",SOURCE:"gone"},"",{argv:def.argv_prefix});
  assert.equal(controls.get("GAIN").input.value,"2");
  assert.match(el("message").textContent,/影像已移除/);
  await select(def.name,{GAIN:"8"},"",{argv:def.argv_prefix});
  assert.equal(controls.get("GAIN").input.value,"8");
  el("restore").onclick();await select(other.name);await select(def.name);
  assert.equal(controls.get("GAIN").input.value,"2");
  controls.get("GAIN").input.value="11";await select(other.name);
  window.commandsUI.resetTask();
  window.test.switchOwner("another");
  await select(def.name);
  assert.equal(controls.get("GAIN").input.value,"2");
});
test("spiceinit 单次 WEB 选择只随明确预览提交，禁用冲突且不带入流程、预设或复用记录",async()=>{
  const {context,controls,el,select,window,readParams,submit}=fixture(),sent=[];
  const field=(name,extra={})=>({name,type:"boolean",mode:"value",...extra});
  const detail={name:"spiceinit",engine:"ISIS",runnable:true,parameters:[
    field("WEB",{default:"false",single_command_only:true}),field("ATTACH",{default:"true"}),
    field("CK",{type:"filename",mode:"file"}),field("PORT",{type:"integer",blocked:"不可改"})]};
  context.api=async(path,method,body)=>{
    if(path.endsWith("spiceinit"))return detail;
    sent.push(body);return {token:"preview",argv:["spiceinit","WEB=true"],summary:"在线"};
  };
  await select("spiceinit");
  const web=controls.get("WEB").input;
  assert.ok(!web.disabled&&controls.get("PORT").input.disabled);
  assert.equal(readParams().WEB,undefined);
  web.value="true";web.oninput();
  assert.match(el("action-note").textContent,/发送影像标签/);
  assert.equal(readParams(true).WEB,undefined);
  el("detail").querySelectorAll("button").find(b=>b.textContent==="加入流程").onclick();
  assert(!window.step);assert.match(el("message").textContent,/关闭 WEB/);
  await submit(false);
  assert.equal(sent[0].params.WEB,"true");
  assert(!el("start").disabled);
  const attach=controls.get("ATTACH").input,ck=controls.get("CK").input;
  attach.value="false";attach.onchange();
  assert.ok(el("start").disabled&&el("preview").disabled);
  assert.match(el("action-note").textContent,/ATTACH/);
  attach.value="";ck.value="/local/time.bc";ck.oninput();
  assert.match(el("action-note").textContent,/CK/);
  web.value="false";web.onchange();assert(!el("preview").disabled);
  await select("spiceinit",{WEB:"true",ATTACH:"true"});
  assert.equal(readParams().WEB,undefined);assert.equal(readParams().ATTACH,"true");
  assert.match(el("message").textContent,/重新开启/);
});
test("原脚本的选项不同，历史参数不能错套，预览和预设操作须带本表单的定义版本",async()=>{
  const {el,context,select,controls,submit}=fixture(),sent=[];
  const def={name:"custom_calc",title:"计算",runnable:true,engine:"custom",spec:program("calc"),
    command_schema:"now",definition_revision:"reviewed",argv_prefix:["/tools/calc.py"],
    parameters:[{name:"GAIN",flag:"--offset",type:"double",mode:"value",preset:"2"}]};
  const item={name:def.name,title:"试验",params:{GAIN:"4"}};
  context.api=async (path,method,body)=>{
    if(method)sent.push([path.split("/").at(-1),body]);
    if(path.endsWith("/preview"))throw Error("自定义程序已更新，请刷新命令库后核对参数再预览");
    if(path.endsWith(def.name))return def;
    return [item];
  };
  await select(def.name,{GAIN:"8"},"",{argv:def.argv_prefix,command_schema:"prior"});
  assert.equal(controls.get("GAIN").input.value,"2");
  assert.match(el("message").textContent,/定义已变更/);
  await select(def.name,{GAIN:"8"},"",{argv:def.argv_prefix,command_schema:"now"});
  assert.equal(controls.get("GAIN").input.value,"8");
  await submit(false);
  assert.match(el("message").textContent,/刷新命令库/);
  assert.equal(el("start").disabled,true);
  await el("presets").onclick();
  el("preset-name").value="新建";
  await el("preset-save").onclick();
  await el("preset-list").querySelectorAll("button").find(b=>b.textContent==="删除").onclick();
  assert.deepEqual(sent.map(([key])=>key),["preview","presets","remove-preset"]);
  assert.ok(sent.every(([,body])=>body.expected_revision==="reviewed"));
});
