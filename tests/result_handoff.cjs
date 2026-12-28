"use strict";
// 离线操作真实成果和交付控件。模拟地图、弹窗和异步接口，不读写成果文件。
const assert=require("node:assert/strict");
const flush=()=>new Promise(done=>setImmediate(done));
function deferred(){
  let resolve,reject;
  const promise=new Promise((ok,bad)=>{resolve=ok;reject=bad;});
  return {resolve,reject,promise};
}
class Element {
  constructor(tag="",text=""){
    Object.assign(this,{tag,text,children:[],value:"",disabled:false,checked:false,dataset:{},style:{setProperty(){}},
      classList:{add(){},remove(){},toggle(){},contains(){return false;}}});
  }
  get textContent(){return this.text+this.children.map(x=>x.textContent).join("");}
  set textContent(text){this.text=text;this.children=[];}
  get childElementCount(){return this.children.length;}
  get options(){return this.children;}
  get selectedOptions(){return this.options.filter(x=>x.value===this.value);}
  get nested(){return this.children.flatMap(x=>[x,...x.nested]);}
  querySelectorAll(key){return this.nested.filter(x=>key==="[data-item]"?x.dataset.item:x.tag===key);}
  querySelector(key){
    if(key==="canvas"||key===".rv-export-body"||key===".xy-loc"||key.startsWith("[value="))return new Element();
    return this.querySelectorAll(key)[0];
  }
  getContext(){return {createLinearGradient:()=>({addColorStop(){}}),fillRect(){}};}
  append(...nodes){
    for(const value of nodes){
      const n=typeof value==="string"?new Element("#text",value):value;
      n.parentElement=this;this.children.push(n);
    }
  }
  add(n){this.append(n);if(this.children.length===1)this.value=n.value;}
  prepend(...items){this.children.unshift(...items);}
  removeAttribute(){}
  replaceChildren(...nodes){
    this.textContent="";this.append(...nodes);
    if(nodes[0]?.tag==="option")this.value=nodes[0].value;
  }
  click(){if(!this.disabled)return this.onclick?.({target:this});}
  showModal(){this.open=true;}
  close(){this.open=false;}
  before(n){n.isConnected=true;dom.set(n.id,n);}
  focus(){} remove(){this.isConnected=false;} addEventListener(){} setAttribute(){} scrollIntoView(){}
}
const dom=new Map();
global.$=key=>{if(!dom.has(key))dom.set(key,new Element());return dom.get(key);};
global.node=(tag,text)=>new Element(tag,text);
global.Option=class extends Element{constructor(text,value){super("option",text);this.value=String(value);}};
global.window={};
global.current={id:"task"};
global.sessionStorage={getItem:()=>""};
global.humanBytes=n=>n+" B";
let map;
class Part {
  constructor(opts){Object.assign(this,opts);}
  getSource(){return this.source;}
  getView(){return this.view;}
  getResolution(){return 1;}
  getCenter(){return [1,1];}
  setCenter(xy){this.center=xy;}
  setResolution(value){this.resolution=value;}
  on(k,fn){this[k]=fn;}
  fit(){} addInteraction(){} addLayer(){} removeLayer(){} addFeature(){} updateSize(){} clear(){} setTarget(){} dispose(){}
}
global.ol={source:{XYZ:Part,Vector:Part},style:{Stroke:Part,Fill:Part,Style:Part,Circle:Part},layer:{Tile:Part,Vector:Part},
  Map:class extends Part{constructor(o){super(o);map=this;}},View:Part,tilegrid:{TileGrid:Part},Feature:Part,
  proj:{Projection:Part},control:{Zoom:Part},geom:{MultiPolygon:Part,LineString:Part,Point:Part},
  interaction:{Pointer:Part},extent:{getCenter:()=>[1,1],containsCoordinate:()=>true}};
const r=k=>$("rv-"+k),run=(id,task_id="task")=>({id,task_id,title:id,revision:1});
const layer=step=>({step,id:step+"/product",role:"product",type:"visual",kind:"ortho",title:step,grid:"g",bands:1});
const book=id=>({version:id+"-v1",run:id,layers:[layer("first"),layer("next")],grids:{
  g:{width:2,height:2,name:"Test",mask:{coordinates:[]},extent:[0,0,2,2],resolution_m:1,proj:"base"}}});
const info={bands:["1"],range:[0,1],palette:"grey"};
const calls=[];
let layers=book,inspect=()=>info;
global.fetch=async(url,options)=>{
  const data=JSON.parse(options.body),[,id,op]=url.match(/production\/([^/]+)\/view\/(.+)$/);
  calls.push([id,op,data]);
  const result=op==="layers"?layers(id):op==="inspect"?inspect(data.layer):op==="profile"?
    {values:[null,null],valid:0,length_m:1,x:[.5,1],y:[.5,1]}:op==="compare"?{area:4,common:4,numeric:true}:null;
  assert.ok(result,"意外请求 "+url);
  return {ok:true,json:()=>result};
};
const exportsSeen=[];
window.resultDelivery={show:(...args)=>exportsSeen.push(args),close(){}};
require("../planetary_workbench/web/result_view.js");
const viewer=window.resultView,choose=name=>r("layers").querySelectorAll("button").find(b=>b.dataset.layer===name+"/product");
$("prod-runs").add(new Option("A","A"));
r("method").replaceChildren(...["swipe","blink","changes","difference"].map(k=>new Option(k,k)));
r("surface").hidden=true;
async function viewChecks(){
  await viewer.show(run("A"),"first/product");
  assert.equal(r("export").disabled,false,r("message").textContent);
  const gate=deferred(),oldExport=r("export").onclick;
  layers=()=>gate.promise;
  const loading=viewer.show(run("B"),"gone/product");
  assert.ok(r("export").disabled,"等待 B 的目录时不得导出 A");
  r("export").click();oldExport();
  assert.deepEqual(exportsSeen,[]);
  gate.resolve(book("B"));await loading;
  assert.match(r("message").textContent,/指定图层已不可用/);
  assert.equal(r("recover").hidden,false);
  assert.ok(r("export").disabled);
  assert.ok(!calls.some(([rid,op])=>rid==="B"&&op==="inspect"),"指定层缺失时不能改用第一层");
  await choose("next").click();r("export").click();
  assert.equal(exportsSeen[0][0].id,"B");assert.equal(exportsSeen[0][1],"next");
  const count=calls.length;
  await viewer.show(run("A","another-task"),"first/product");
  assert.equal(calls.length,count);
  assert.match(r("run").textContent,/B/);
  layers=book;
  await viewer.show(run("A"),"first/product");
  r("line").click();
  for(const xy of [[.5,.5],[1,1]])map.singleclick({coordinate:xy});
  await flush();
  assert.ok(!r("csv").disabled&&!r("profile").hidden);
  inspect=()=>Promise.reject(Error("图层文件已变化"));
  await choose("next").click();
  assert.ok(r("csv").disabled&&r("profile").hidden,"核验失败不能导出上一层剖面");
  assert.match(r("recover-action").textContent,/重试/);
  assert.equal(r("grid").textContent,"");
  const before=calls.length;
  map.singleclick({coordinate:[1,1]});await flush();
  assert.equal(calls.length,before,"空图不能按先前网格查值");
  inspect=()=>info;
  await r("recover-action").click();
  assert.equal(r("recover").hidden,true);
  await choose("first").click();r("versus").click();await flush();
  assert.match(r("change-info").textContent,/导出差分/);
  inspect=()=>Promise.reject(Error("图层文件已变化"));
  await choose("next").click();
  assert.equal(r("change-info").textContent,"","核验失败不能保留上一层差分");
  assert.ok(r("compare").hidden&&r("export").disabled);
  // 打开指定层时用户马上点选另一层，之前的复查意图不可自动转移。
  const slow=deferred(),gaps=[];
  window.resultIssues={install(s){
    s.layerHook=()=>{r("gaps").disabled=false;};
    r("gaps").onclick=()=>gaps.push(s.layer.id);
  }};
  inspect=id=>id==="first/product"?slow.promise:info;
  const opening=viewer.show(run("A"),"first/product",true);await flush();
  await choose("next").click();
  slow.resolve(info);await opening;
  assert.deepEqual(gaps,[]);
  r("gaps").click();assert.deepEqual(gaps,["next/product"]);
  viewer.close();
}

async function productChecks(){
  const before=layers,oldInspect=inspect;
  layers=id=>({...book(id),layers:[
    {...layer("dem"),kind:"dem",type:"elevation",unit:"m",title:"DEM 与交会误差栅格"},
    {...layer("mosaic"),kind:"mosaic",title:"正射镶嵌与重叠统计"}
  ]});
  inspect=()=>info;
  try{
    await viewer.show(run("A"),"dem/product");
    assert.equal(choose("dem").textContent,"高程 DEM");
    r("search").value="dom";r("search").oninput();
    assert.equal(choose("dem"),undefined);
    assert.equal(choose("mosaic").textContent,"正射 DOM");
    await choose("mosaic").click();
    assert.match(r("map-label").textContent,/正射 DOM/);
    r("search").value="重叠统计";r("search").oninput();
    assert.ok(choose("mosaic"),"原有步骤名仍能检索到成品");
  }finally{
    r("search").value="";viewer.close();layers=before;inspect=oldInspect;
  }
}

async function seriesChecks(){
  const original=global.fetch,confirm=global.confirm;
  const events=[];
  const peer={run:"B",version:"B-v1",layer:"first/product",band:1,sha256:"hashB"};
  const calculated="2026-01-01T12:00:00Z";
  const row={common:2,gained:1,lost:0,neither:0,unassessed:1,outside_b:0,unsupported:1,rmse:1,bias:1,mae:1,
    sites:{gained:{point:[1.5,.5],row:1,column:1}},peak:{point:[.5,.5],row:1,column:0,delta:1},
    sources:{a:{unfilled:2},b:{unfilled:2,lola:1},gained:{lola:1}},unfilled:{common:2,bias:1,rmse:1,mae:1}};
  const stats={anchor_area:4,area:4,common:2,results:[row],pairs:[row],calculated,
    versions:["A","B"].map((run,i)=>({run,matching:i?"asp_bm":"asp_mgm",weighting:null,
      cameras:[{basis:"run_bundle",run_id:"control",version:"v3",network_sha256:"f".repeat(64)}]})),
    weights:{cells:0,contributions:[null,null]}};
  let saved={peers:[peer]};
  global.confirm=()=>true;
  layers=id=>({...book(id),layers:[{...layer("first"),kind:"dem",type:"elevation",unit:"m",sha256:"hash"+id}]});
  inspect=()=>info;
  $("prod-runs").add(new Option("B","B"));
  $("prod-runs").options[0].dataset.method="MGM";
  $("prod-runs").options[1].dataset.method="BM";
  global.fetch=async(url,options)=>{
    const op=url.split("/").at(-1);
    if(!op.startsWith("series_")&&op!=="probe")return original(url,options);
    const body=JSON.parse(options.body);
    events.push({op,body});
    if(op==="series_save")saved={peers:body.peers,result:stats,calculated};
    const value=op==="series_read"?saved:op==="series_compare"?stats:op==="probe"?
      {row:1,column:1,inside:false,values:[]}:{peers:saved.peers,calculated};
    return {ok:true,json:()=>value};
  };
  const group=()=>r("series-store"),button=text=>group().querySelectorAll("button").find(b=>b.textContent.includes(text));
  try{
    await viewer.show(run("A"),"first/product");r("versus").click();await flush();
    await button("恢复对照组").click();
    assert.match(group().textContent,/尚无保存的统计/);
    await button("共同有值格").click();
    assert.match(group().textContent,/不可评估 1/);
    assert.match(group().textContent,/新增 有值格 · LOLA 补缺 1/);
    await button("保存对照组").click();
    assert.deepEqual(Object.keys(events.at(-1).body).sort(),["band","layer","peers","version"]);
    assert.ok(button("定位新增"));
    viewer.close();
    await viewer.show(run("A"),"first/product");r("versus").click();await flush();
    await button("恢复对照组").click();
    assert.match(group().textContent,/已恢复 .*的统计/);
    assert.match(group().textContent,/MGM 匹配.*本次平差.*控制网 control.*BM 匹配.*本次平差/);
    assert.doesNotMatch(group().textContent,/调权方式未知|同格贡献未知|相机 未知/);
    assert.equal(events.filter(e=>e.op==="series_compare").length,1,"重开不能自动重扫栅格");
    await button("定位新增").click();await flush();
    assert.equal(r("run-b").value,"B");
    r("method").value="swipe";r("method").onchange();await flush();
    assert.match(r("map-label").textContent,/A MGM \/ B BM/);
    assert.deepEqual(map.getView().center,[1.5,.5]);
    assert.deepEqual(events.at(-1).body.point,[1.5,.5]);
    assert.ok(button("定位最大绝对差"),"定位切换 B 后保留整组统计");
    saved={peers:[peer],stale:true};
    await button("恢复对照组").click();
    assert.match(group().textContent,/样本.*重新计算/);
    assert.equal(button("定位新增"),undefined);
  }finally{
    viewer.close();global.fetch=original;global.confirm=confirm;layers=book;
  }
}

async function flagChecks(){
  const flag=k=>r("flag-"+k),original=global.fetch,requests=[];
  const risks={...layer("merged"),id:"merged/risks",kind:"dem",role:"risks",type:"flags",bits:{1:"冲突",2:"待复核"}};
  layers=id=>({...book(id),layers:[risks,layer("next")]});
  inspect=()=>info;
  flag("stop").hidden=true;
  // 允许旧请求在取消后返回，验证它不会移动新图的光标或解锁另一轮查找。
  global.fetch=async(url,options)=>{
    if(!/\/(flag_seek|probe)$/.test(url))return original(url,options);
    const gate=deferred();
    requests.push({...gate,action:url.split("/").at(-1),body:JSON.parse(options.body),signal:options.signal});
    return {ok:true,json:()=>gate.promise};
  };
  const idle=()=>flag("stop").hidden&&!flag("prev").disabled&&!flag("next").disabled;
  const start=key=>{
    const before=requests.length,done=flag(key).click();
    assert.equal(requests.length,before+1);
    assert.equal(requests.at(-1).action,"flag_seek");
    assert.ok(!flag("stop").hidden&&flag("prev").disabled&&flag("next").disabled);
    return {...requests.at(-1),done};
  };
  try{
    await viewer.show(run("A"),risks.id);
    const old=start("next");
    r("close").click();
    assert.ok(old.signal.aborted);
    current.id="another-task";
    await viewer.show(run("B",current.id),risks.id);
    assert.ok(idle(),"查找中关窗再打开，上一处和下一处必须恢复");
    const reverse=start("prev");
    old.resolve({row:1,column:1});await old.done;
    assert.equal(requests.length,2,"已关闭的查找不能再读取像元");
    assert.ok(!flag("stop").hidden&&flag("next").disabled,"旧回执不能结束新查找");
    flag("filter").value="2";flag("filter").onchange();
    assert.ok(reverse.signal.aborted&&idle());
    const next=start("next");
    assert.equal(next.body.flag_mask,2);
    assert.equal(next.body.cursor,0);
    reverse.resolve({row:1,column:0});await reverse.done;
    assert.equal(requests.length,3,"切换筛选后不得定位到旧标记");
    flag("stop").click();
    assert.ok(next.signal.aborted&&idle());
    next.resolve({cursor:1});await next.done;
    assert.equal(requests.length,3,"停止后不能继续翻查下一块");
    const changing=start("next");
    await choose("next").click();
    changing.resolve({row:0,column:1});await changing.done;
    assert.ok(changing.signal.aborted&&idle());
    assert.equal(requests.length,4,"更换图层后不得使用之前的标记");
    await viewer.show(run("B",current.id),risks.id);
    const resumed=start("prev");
    resumed.resolve({row:0,column:0});await flush();
    const probe=requests.at(-1);
    assert.equal(probe.action,"probe");
    assert.deepEqual(probe.body.point,[.5,1.5]);
    probe.resolve({row:0,column:0,inside:false,values:[]});
    await resumed.done;
    assert.ok(idle());
    assert.match(r("readout").textContent,/行 0 · 列 0/);
  }finally{
    viewer.close();global.fetch=original;current.id="task";layers=book;
  }
}

async function planarChecks(){
  require("../planetary_workbench/web/result_planar.js");
  const xy=k=>r("xy-"+k),s={book:book("A"),layer:layer("first"),preset:info,map:{updateSize(){}}};
  const saved={id:"inspection1",created:"2026-01-01",purpose:"tune",evidence:"tune",reasons:[],notes:[],groups:{},
    source:"参照",frame:"MOON",basis:{sha256:"sha"},stats:{total:1,n:1,east:{},north:{},radial:{rmse:1}},
    cells:[],limit_m:null,rows:[{id:"P1",image:{},ref:{},status:"ok",radial_m:1}]};
  const sent=[],empty=()=>{};
  window.resultPlanar.install(s,{el:r,fmt:String,valid:()=>true,press:empty,sidebar:empty,tool:empty,notify:empty,features:empty,
    call:async(s,op)=>{
      sent.push(op);
      if(op==="xy_setup"&&sent.length===1)return {history:[],statuses:{ok:"有效"},max_rows:80};
      if(op==="xy_run")return saved;
      throw Error("模拟历史读取失败");
    }});
  await r("xy").click();
  xy("source").value="参照";xy("source").oninput();
  xy("frame").checked=true;xy("frame").onchange();
  await xy("save").click();
  assert.deepEqual(sent,["xy_setup","xy_run","xy_setup"]);
  assert.equal(xy("history").value,saved.id);
  assert.ok(!xy("result").hidden&&xy("edit").hidden);
  assert.match(xy("result").textContent,/P1/);
  assert.match(xy("note").textContent,/已保存.*未刷新/);
}

const a=book("A"),group={run:a.run,version:a.version,mode:"dom",
  items:a.layers.map((x,i)=>({...x,run:a.run,sha256:(i?"2":"1").repeat(64),size:11})),attachments:[],record:"e".repeat(64)};
const record=id=>({id,created:"2026-01-02",evidence:"dependent",n:2,total:2});
const setup={task_id:"task",version:a.version,selected:"first/product",runs:[group],checks:[],planar:[record("old"),record("requested")],
  capabilities:{pdf:false,qgis:false},defaults:{format:"cog"}};
const previous={id:"job1",task_id:"task",run:a.run,plan_hash:"b".repeat(64),status:"succeeded",facts:{title:"上一次"},count:3,bytes:20,
  assets:0,asset_bytes:0,path:"/mock/old",
  choices:{version:a.version,layer:setup.selected,options:{format:"cog",xy:"old",xy_points:true},directory:"/mock",
    groups:[{run:a.run,version:a.version,record:group.record,layers:[setup.selected]}]}};
let status=async()=>previous;
const apiCalls=[];
const validPreview=body=>{
  const layers=body.groups.flatMap((g,i)=>setup.runs[i].items.filter(row=>g.layers.includes(row.id)));
  return {hash:"a".repeat(64),task_id:setup.task_id,version:a.version,run:a.run,current:group.items[0],
  layer:body.layer,formats:body.options,directory:body.directory,attachments:[],
  runs:setup.runs.map(g=>({id:g.run,version:g.version,record:g.record,mode:g.mode})),
  files:layers.length,layers,source_bytes:layers.reduce((n,g)=>n+g.size,0),
  assets:0,asset_bytes:0,peak_bytes:120,available_bytes:450,broken:[]};
};
let preview=validPreview,start;
global.api=async(path,method,body)=>{
  apiCalls.push([path,body]);
  if(path.endsWith("/delivery_setup"))return setup;
  if(path.endsWith("/delivery_status"))return status();
  if(path.endsWith("/delivery_plan"))return preview(body);
  if(path.endsWith("/delivery_start")&&start)return start(body);
  throw Error("意外请求 "+path);
};
async function deliveryChecks(){
  require("../planetary_workbench/web/result_delivery.js");
  const delivery=window.resultDelivery;
  status=async()=>{throw Error("模拟中断");};
  await delivery.show(run("A"),"first",a,{xy:"requested"});
  r("dialog").onclose();
  assert.ok(r("export-dialog").open,"迟到的成果关闭事件不能连带关闭独立交付");
  assert.ok(!r("export-recheck").hidden&&r("preview-export").disabled);
  status=async()=>previous;
  r("export-recheck").click();await flush();
  assert.equal(r("planar").value,"requested","重查状态后应带入本次指定检验");
  assert.match(r("groups").textContent,/参考 DEM 正射与 DOM/);
  assert.ok(!r("xy_points").checked&&!r("extras_ack").checked,"本次不得附加上批的点位");
  await r("preview-export").click();
  const [path,plan]=apiCalls.at(-1);
  assert.match(path,/A\/view\/delivery_plan$/);
  assert.equal(plan.options.xy,"requested");
  assert.ok(!plan.options.xy_points&&!plan.options.extras_ack);
  assert.equal(r("export-go").disabled,false);
  r("output").value="/新交付目录";
  r("export-options").oninput({target:r("output")});
  assert.ok(r("export-go").disabled,"原生目录变更通知必须使旧计划失效");
  assert.equal(r("export-note").textContent,"");
  await r("preview-export").click();
  assert.equal(apiCalls.at(-1)[1].directory,"/新交付目录");
  assert.equal(r("export-go").disabled,false);
  r("output").value="/新交付目录 ";
  r("export-options").oninput({target:r("output")});
  assert.ok(r("export-go").disabled);
  await r("preview-export").click();
  assert.equal(apiCalls.at(-1)[1].directory,r("output").value,"保留交付目录的末尾空格");
  const before=apiCalls.length;
  current.id="other";
  await r("export-go").click();
  assert.equal(apiCalls.length,before,"任务变化不能提交旧版计划");
  delivery.close();
  await delivery.show(run("A"),"first",a);
  assert.ok(!r("export-dialog").open);
  current.id="task";

  // 旧批次尚在运行，完成后才可带入新的高程检验。取消本身不等于确认附件。
  const timer=global.setTimeout;
  let poll;
  try{
    global.setTimeout=fn=>{poll=fn;return 1;};
    setup.checks=[{id:"height",label:"本版高程",status:"tuning",comparison_only:true,record:"5".repeat(64),version:"8".repeat(64),index_version:"9".repeat(64),
      items:[{id:"check/product",role:"product",sha256:"d".repeat(64),size:17}],
      attachments:[{id:"check",role:"spots",sha256:"e".repeat(64),size:15}]}];
    setup.checks.push({...setup.checks[0],id:"empty",status:"not_evaluated"},
      {...setup.checks[0],id:"dependent",status:"dependent",comparison_only:false});
    status=async()=>({...previous,status:"running",percent:25});
    await delivery.show(run("A"),"first",a,{check:"height"});
    assert.ok(r("preview-export").disabled);
    status=async()=>({...previous,status:"cancelled"});
    await poll();
    assert.equal(r("exam").value,"height");
    assert.match(r("exam").textContent,/仅作高程对照 · height/);
    assert.match(r("exam").textContent,/仅作高程对照 · 无有效样本 · empty/);
    assert.match(r("exam").textContent,/相关性未排除/);
    assert.equal(r("planar").value,"");
    assert.ok(!r("spots").checked&&!r("xy_points").checked&&!r("extras_ack").checked);
  }finally{global.setTimeout=timer;}
  const check=setup.checks[0];
  r("spots").checked=true;r("export-options").oninput({target:r("spots")});r("extras_ack").checked=true;
  const withExam=(body,mutate={})=>{
    const p=validPreview(body);
    p.runs.push({id:check.id,record:check.record,mode:"height_check",snapshot:check.version,version:check.index_version,...mutate});
    p.layers.push({run:check.id,...check.items[0]});p.files++;p.source_bytes+=17;
    return {...p,assets:1,asset_bytes:15,attachments:[{run:check.id,...check.attachments[0]}]};
  };
  preview=withExam;
  await r("preview-export").click();
  assert.ok(!r("export-go").disabled,r("export-note").textContent);
  assert.match(r("export-note").textContent,/逐点高差表 1 份/);
  for(const change of [{record:"4".repeat(64)},{snapshot:"1".repeat(64)},{version:check.version},{mode:"dom"},{id:group.run}]){
    preview=body=>withExam(body,change);
    await r("preview-export").click();
    assert.ok(r("export-go").disabled,"上游高程检验的版本不可替换");
  }
  preview=validPreview;
  status=async()=>previous;
  await delivery.show(run("A"),"first",a,{xy:"removed"});
  assert.ok(r("preview-export").disabled&&r("export-go").disabled);
  assert.match(r("export-note").textContent,/指定检验已不可用/);
  await delivery.show(run("A"),"first",a);
  assert.equal(r("planar").value,"old","普通重开仍应恢复本版上次的选择");
  assert.ok(r("xy_points").checked&&!r("extras_ack").checked);
  status=async()=>({...previous,choices:{...previous.choices,groups:[{...previous.choices.groups[0],record:"a".repeat(64)}]}});
  await delivery.show(run("A"),"first",a);
  assert.match(r("export-note").textContent,/未沿用上次/);
  assert.match(r("export-last").textContent,/历史导出/);
  assert.ok(!r("xy_points").checked&&r("output").value==="");
  status=async()=>({...previous,choices:{...previous.choices,options:{
    format:"cog",check:"deleted",pdf:true,qgis:true,clouds:true,spots:true,xy_points:true}}});
  await delivery.show(run("A"),"first",a);
  assert.match(r("export-note").textContent,/高程检验.*未沿用上次/);
  assert.match(r("export-last").textContent,/历史导出.*deleted/);
  assert.equal(r("output").value,"");
  status=async()=>({...previous,choices:{...previous.choices,options:{
    format:"cog",pdf:true,qgis:true,clouds:true,spots:true,xy_points:true}}});
  await delivery.show(run("A"),"first",a);
  for(const k of ["qgis","pdf","clouds","spots","xy_points"])
    assert.ok(r(k).disabled&&!r(k).checked,k+" 不可用时不得复用上次的选择");
  assert.match(r("export-note").textContent,/PDF.*QGIS.*点云/);
  await r("preview-export").click();
  assert.ok(!apiCalls.at(-1)[1].options.pdf&&!apiCalls.at(-1)[1].options.clouds);
  for(const invalid of [{hash:""},{task_id:"elsewhere"},{version:"old"},{directory:"/other"},{runs:[]},
      {layer:"next/product"},{run:"B"},{files:0},{formats:{}},{assets:null},{source_bytes:12},
      {current:group.items[1]},{layers:[group.items[1]]},{layers:[{...group.items[0],run:"other"}]},
      {layers:[{...group.items[0],role:"spots"}]},{layers:[{...group.items[0],sha256:"f".repeat(64)}]}]){
    preview=body=>({...validPreview(body),...invalid});
    await r("preview-export").click();
    assert.ok(r("export-go").disabled,"不完整或错版的回执不能开启导出");
    assert.match(r("export-note").textContent,/预演不完整/);
  }
  const hold=deferred();
  preview=body=>hold.promise.then(()=>validPreview(body));
  const waiting=r("preview-export").click();
  r("output").value="/changed";
  hold.resolve();await waiting;
  assert.ok(r("export-go").disabled);
  preview=validPreview;r("format").value="none";
  await r("preview-export").click();
  assert.ok(!r("export-go").disabled,"仅质检允许零张原图");
  const table={id:"merged",role:"joint-points",size:24,sha256:"c".repeat(64)};
  const parent={...group,run:"sourceB",mode:"terrain_fusion",items:[],joint_points:true,attachments:[table]};
  setup.runs.push(parent);
  await delivery.show(run("A"),"first",a);
  r("output").value="/交付";r("format").value="none";
  r("joint_points").checked=true;
  r("export-options").oninput({target:r("joint_points")});
  assert.ok(!r("extras_ack").checked);
  const beforeJointTable=apiCalls.length;
  await r("preview-export").click();
  assert.equal(apiCalls.length,beforeJointTable,"坐标表需单独确认附件后才可预演");
  r("extras_ack").checked=true;
  const asset={run:parent.run,...table},registered={assets:1,asset_bytes:24,attachments:[asset],joint_points:[{run:parent.run,size:24}]};
  for(const invalid of [{joint_points:undefined},{asset_bytes:23},{asset_bytes:25},{assets:0},{attachments:[]},
      {joint_points:[{run:parent.run,size:23}]},{joint_points:[{run:"other",size:24}]},
      {attachments:[{...asset,run:"other"}]},{attachments:[{...asset,id:"old"}]},
      {attachments:[{...asset,role:"cloud"}]},{attachments:[{...asset,sha256:"e".repeat(64)}]},
      {assets:2,asset_bytes:48,attachments:[asset,asset],joint_points:[asset,asset]}]){
    preview=body=>({...validPreview(body),...registered,...invalid});
    await r("preview-export").click();
    assert.ok(r("export-go").disabled);
    assert.match(r("export-note").textContent,/未能核实逐点联合表/);
  }
  preview=body=>({...validPreview(body),...registered});
  await r("preview-export").click();
  assert.ok(!r("export-go").disabled);
  assert.match(r("export-note").textContent,/逐点联合表 CSV 来自上游运行 sourceB.*投影坐标/);
  const input={id:"original",role:"input",size:50,sha256:"f".repeat(64)};
  group.attachments=[input];
  parent.attachments.push(input);
  r("inputs").checked=true;
  r("export-options").oninput({target:r("inputs")});
  assert.ok(!r("extras_ack").checked,"新增附件必须单独复核");
  r("extras_ack").checked=true;
  const original={...input,run:a.run};
  const mixed={...registered,attachments:[original,asset],assets:2,asset_bytes:74};
  for(const invalid of [{asset_bytes:75},{asset_bytes:73},{assets:1},
      {attachments:[{...original,size:51},{...asset,size:23}]},{attachments:[original,original]},
      {attachments:[original,{...asset,role:"input"}]}]){
    preview=body=>({...validPreview(body),...mixed,...invalid});
    await r("preview-export").click();
    assert.ok(r("export-go").disabled);
  }
  preview=body=>({...validPreview(body),...mixed});
  await r("preview-export").click();
  assert.ok(!r("export-go").disabled,"同一份输入只计一次");
  assert.match(r("export-note").textContent,/2 个文件（74 B）.*输入影像 1 份.*逐点联合表 1 份/);
  const complete={...previous,id:"new",plan_hash:"a".repeat(64),bytes:301,count:11,assets:2,asset_bytes:74};
  start=async body=>{
    assert.deepEqual(Object.keys(body).sort(),["hash","plan"]);
    complete.choices={...body.plan,options:{...body.plan.options,extras_ack:false}};
    return {...complete,asset_bytes:73};
  };
  await r("export-go").click();
  assert.ok(!r("export-recheck").hidden&&r("preview-export").disabled&&r("export-last").hidden);
  assert.ok(!r("extras_ack").checked,"提交确认后不保留授权");
  status=async()=>complete;
  await r("export-recheck").click();await flush();
  assert.match(r("export-last").textContent,/已核验 11 个文件.*其中附件 2 份 · 74 B/);
  assert.ok(!r("preview-export").disabled&&r("export-go").disabled);
  group.attachments=[];
  setup.runs.pop();
  preview=validPreview;
  status=async()=>({...previous,status:"stale",activity:"原目录已变化"});
  await delivery.show(run("A"),"first",a);
  assert.match(r("export-last").textContent,/文件待复核.*原目录已变化/);
  assert.ok(!r("export-recheck").hidden&&r("export-open").hidden&&!r("preview-export").disabled);
  status=async()=>previous;
  await r("export-recheck").click();await flush();
  assert.match(r("export-last").textContent,/已核验 3 个文件/);
  assert.ok(r("export-recheck").hidden);
  for(const [values,label] of [[0,/无可抽查的有效值/],[undefined,/抽查数未记录/],[1,/1 个有效波段值/]]){
    status=async()=>({...previous,proof:{qgis:{layers:1,values}}});
    await delivery.show(run("A"),"first",a);
    assert.match(r("export-last").textContent,label);
  }
  for(const fault of [{count:null},{asset_bytes:1},{asset_bytes:21,assets:1},{assets:3,asset_bytes:4},
      {plan_hash:""},{task_id:"other"},{run:"B"},{choices:{}},{status:"none"}]){
    status=async()=>({...previous,...fault});
    await delivery.show(run("A"),"first",a);
    assert.ok(r("preview-export").disabled&&!r("export-recheck").hidden&&r("export-last").hidden);
  }
  delivery.close();

  // 单独点正射或缺一个成果时，不提供一键选择两幅主图。
  status=async()=>previous;
  group.mode="stereo_dom";
  const scene=step=>({...group.items[0],...layer(step)});
  const pairB=()=>r("groups").nested.find(e=>e.tag==="button"&&e.textContent==="只选 DEM 和 DOM");
  for(const main of ["dem","mosaic","ortho-01"]){
    group.items=["dem","mosaic","ortho-01"].map(scene);
    group.items.push({...scene("dem"),id:"dem/error",role:"error"});
    setup.selected=main+"/product";
    await delivery.show(run("A"),main,a);
    if(main==="ortho-01")assert.equal(pairB(),undefined);
    else{
      const rows=r("groups").querySelectorAll("[data-item]");
      assert.deepEqual(rows.filter(e=>e.disabled).map(e=>e.dataset.item),[setup.selected]);
      for(const e of rows)e.checked=true;
      r("export-go").disabled=false;
      await pairB().click();
      assert.ok(r("export-go").disabled,"改动交付范围需重新检查");
      assert.deepEqual(rows.filter(e=>e.checked).map(e=>e.dataset.item),["dem/product","mosaic/product"]);
    }
    delivery.close();
  }
  setup.selected="dem/product";group.items=[scene("dem")];
  await delivery.show(run("A"),"dem",a);
  assert.equal(pairB(),undefined);
  delivery.close();
}
async function heightDeliveryChecks(){
  require("../planetary_workbench/web/height_check.js");
  const delivery=window.resultDelivery;
  const exam=(key,diameter_m)=>({id:key.repeat(32),diameter_m,status:"tuning",label:"同版 DEM",
    version:(key+"a").repeat(32),index_version:(key+"b").repeat(32),record:(key+"c").repeat(32),
    items:[{id:"residuals/product",role:"product",sha256:key.repeat(64),size:17}],attachments:[]});
  const center=exam("1",0),wide=exam("2",5);
  const upstream={...group,run:"parent",mode:"dem",record:"d".repeat(64),version:"parent-v3",items:[]};
  group.mode="dem";
  group.items=[{...group.items[0],...layer("first"),kind:"dem",type:"elevation"}];
  Object.assign(setup,{selected:"first/product",runs:[group,upstream],checks:[center,wide],unavailable_checks:1});
  const linked=(c,raster=true)=>({run:c.id,record:c.record,version:c.index_version,
    layers:raster?c.items.map(item=>item.id):[]});
  const old={...previous,choices:{...previous.choices,options:{format:"cog",check:center.id},
    groups:[...previous.choices.groups,{run:upstream.run,record:upstream.record,version:upstream.version,layers:[]},linked(center)]}};
  status=async()=>old;
  preview=body=>{
    const p=validPreview(body),c=setup.checks.find(row=>row.id===body.options.check);
    p.runs.push({id:c.id,record:c.record,mode:"height_check",snapshot:c.version,version:c.index_version});
    if(body.options.format!=="none"){
      p.layers.push({run:c.id,...c.items[0]});p.files++;p.source_bytes+=c.items[0].size;
    }
    return p;
  };
  await delivery.show(run("A"),"first",a);
  assert.equal(r("exam").value,center.id);
  assert.match(r("cap").textContent,/1 份高程检验.*排除/);
  assert.match(r("export-last").textContent,/上次导出记录.*11111111.*中心取样/);
  r("exam").value=wide.id;r("export-options").oninput({target:r("exam")});
  assert.ok(r("export-last").hidden&&r("export-open").hidden,"改选直径后不再展示旧回执");
  await r("preview-export").click();
  assert.match(r("export-note").textContent,/附高程检验 22222222.*直径 5 m/);
  const finished=(body,c,id)=>({...previous,id,plan_hash:body.hash,
    choices:{...body.plan,options:{...body.plan.options,check:c.id,extras_ack:false},
      groups:[...body.plan.groups,linked(c,body.plan.options.format!=="none")]}});
  const blocked=()=>assert.ok(!r("export-recheck").hidden&&r("export-last").hidden&&
    r("preview-export").disabled&&r("export-go").disabled,r("export-note").textContent);
  let correct;
  start=async body=>{
    assert.equal(body.plan.options.check,wide.id);
    correct=finished(body,wide,"job2");
    // Both inspections belong to this DEM. The returned plan_hash alone cannot disambiguate them.
    return finished(body,center,"job2");
  };
  await r("export-go").click();blocked();
  assert.match(r("export-note").textContent,/交付回执.*与本次预演不符/);
  const [main,parent,inspection]=correct.choices.groups;
  for(const groups of [[main,parent],[main,parent,inspection,linked(center)],[main,main,inspection],
      [main,{...parent,record:"f".repeat(64)},inspection],[main,parent,{...inspection,version:wide.version}],
      [main,parent,{...inspection,layers:[]}],[main,parent,linked(center)]]){
    status=async()=>({...correct,choices:{...correct.choices,groups}});
    await r("export-recheck").click();await flush();blocked();
  }
  status=async()=>correct;
  await r("export-recheck").click();await flush();
  assert.ok(!r("export-last").hidden&&r("export-recheck").hidden);
  assert.match(r("export-last").textContent,/22222222.*直径 5 m.*已核验/);

  // Report-only exports still include the frozen inspection group but no raster layer IDs.
  await delivery.show(run("A"),"first",a);
  assert.equal(r("exam").value,wide.id);
  r("format").value="none";r("export-options").oninput({target:r("format")});
  await r("preview-export").click();
  start=async body=>finished(body,wide,"job3");
  await r("export-go").click();
  assert.ok(!r("export-last").hidden&&!r("preview-export").disabled);
  assert.match(r("export-last").textContent,/22222222.*直径 5 m.*已核验/);

  // History stays readable without borrowing the sampling method or layers of a replaced inspection.
  status=async()=>old;
  for(const checks of [[wide],[{...center,index_version:"8".repeat(64),diameter_m:20},wide],
      [{...center,record:"7".repeat(64)},wide]]){
    setup.checks=checks;
    await delivery.show(run("A"),"first",a);
    assert.equal(r("exam").value,"");
    assert.equal(r("output").value,"");
    assert.match(r("export-last").textContent,/历史导出.*11111111.*已核验/);
    assert.doesNotMatch(r("export-last").textContent,/中心取样|直径/);
    assert.match(r("export-note").textContent,/未沿用上次/);
  }
  delivery.close();
}
async function primaryHeightDeliveryChecks(){
  const delivery=window.resultDelivery;
  const parent={run:"8".repeat(32),mode:"dem",record:"9".repeat(64),version:"parent-v3",attachments:[],
    items:[{...layer("dem"),run:"8".repeat(32),kind:"dem",type:"elevation",sha256:"6".repeat(64),size:13}]};
  const inspection={status:"tuning",comparison_only:true,sampling_source:"matched",diameter_m:5,
    parent:parent.run,step:"dem"};
  Object.assign(group,{mode:"height_check",inspection,
    items:[{...group.items[0],...layer("residuals"),kind:"height_check",type:"residual",title:"格内平均高差"}]});
  Object.assign(setup,{selected:"residuals/product",runs:[group,parent],checks:[],unavailable_checks:0});
  const open=()=>delivery.show(run("A"),"residuals",a);
  const verify=text=>assert.match(text,/仅作高程对照.*直径 5 m.*上游 DEM 88888888/);
  status=async()=>({status:"none"});
  preview=validPreview;
  await open();
  verify(r("export-about").textContent);
  assert.ok(r("exam-label").hidden);
  r("output").value="/mock";
  r("format").value="none";
  await r("preview-export").click();
  verify(r("export-note").textContent);
  let receipt;
  start=async body=>{
    assert.equal(body.plan.options.check,null);
    assert.deepEqual(body.plan.groups.map(g=>g.layers),[[],[]]);
    return receipt={...previous,choices:{...body.plan,title:"格内平均高差"},plan_hash:body.hash};
  };
  await r("export-go").click();
  verify(r("export-last").textContent);
  status=async()=>receipt;
  await open();
  verify(r("export-last").textContent);
  for(const patch of [{version:"other"},{layer:"other/product"},
      {groups:receipt.choices.groups.map((q,i)=>i?q:{...q,record:"7".repeat(64)})},
      {groups:receipt.choices.groups.map((q,i)=>i?{...q,version:"older"}:q)}]){
    status=async()=>({...receipt,choices:{...receipt.choices,...patch}});
    await open();
    verify(r("export-about").textContent);
    assert.match(r("export-last").textContent,/已核验/);
    assert.doesNotMatch(r("export-last").textContent,/直径|中心取样|仅作高程对照|上游 DEM/);
  }
  status=async()=>({status:"none"});
  for(const [source,diameter,label] of [["matched",0,/中心取样/],["snapshot",5,/直径 5 m（据冻结方案）/],
      ["unknown",undefined,/取样未核实/],["conflict",undefined,/取样记录不一致/]]){
    group.inspection={sampling_source:source,diameter_m:diameter,status:"not_evaluated",comparison_only:true};
    await open();
    const text=r("export-about").textContent;
    assert.match(text,label);
    assert.match(text,/仅作高程对照 · 无有效样本/);
    assert.doesNotMatch(text,/88888888/);
    if(diameter===undefined)assert.doesNotMatch(text,/中心取样|直径/);
  }
  delivery.close();
}
async function assessmentChecks(){
  global.document={activeElement:null};
  global.MutationObserver=class{observe(){}};
  require("../planetary_workbench/web/result_assessment.js");
  $("prod-runs").value="A";current.id="task";
  const sha256="a".repeat(64),step={id:"dem",kind:"dem",files:[{role:"product",sha256}],result:{}};
  const data={...run("A"),hash:"hash",snapshot:{options:{}},completed:[step],status:"succeeded"};
  for(const [comparison_only,status,label] of [[true,"tuning","仅作高程对照"],[undefined,"tuning","调参验证"],
    [true,"reused","重复使用的终检组"],[true,"not_evaluated","仅作高程对照 · 无有效样本"]]){
    const sample={status,comparison_only,n:20,total:20,groups:1,rmse:6.0183};
    const product={id:"dem",name:"DEM",label:"立体 DEM",spacing:4,status:"已核对",kind:"dem",sha256,
      warnings:[],findings:[],basis:{valid:6},counts:{valid:6,area:6,missing:0},
      inspection:{records:1,usable:1,sample,single_track:true}};
    if(status==="not_evaluated")product.inspection={records:1,usable:0,empty_comparison:true};
    global.api=async()=>({...data,attempt:null,updated_at:null,run:"A",version:"c".repeat(64),products:[product]});
    window.resultAssessment.clear();window.resultAssessment.draw(data);await flush();
    const text=$("prod-assessment").textContent;
    if(status==="not_evaluated"){assert.ok(text.includes(label),text);continue;}
    assert.ok(text.includes(label+" · 20/20"),text);
    assert.match(text,/不能作为多轨独立检核/);
  }
  // The reference is the *other* run. A high median can also occur after bundle adjustment.
  for(const adjusted of [false,true]){
    const peerId="1".repeat(32),select=$("prod-runs");
    const options=["A",peerId].map(value=>Object.assign(new Option(value,value),{
      dataset:{status:"succeeded",stereoPair:"key",stereoBundle:String(value==="A"?adjusted:!adjusted)}}));
    select.replaceChildren(...options);
    const geometry={adjusted,review:true,count:90,median_m:3.516,pixel_m:1,
      peer:{id:peerId,adjusted:!adjusted,count:90,median_m:1}};
    const product={id:"dem",name:"DEM",label:"高程",spacing:5,kind:"dem",sha256,
      status:"统计范围内均有值",warnings:[],findings:[],basis:{valid:6},counts:{valid:6,area:6,missing:0},
      inspection:{records:0,usable:0},geometry,measurements:{point_mean_m:3.5}};
    const info={...data,snapshot:{options:{bundle:adjusted}}};
    global.api=async(_,method,body)=>{
      assert.equal(body.assessment.stereo_peer,peerId);
      return {...info,attempt:null,updated_at:null,run:"A",version:"c".repeat(64),products:[product]};
    };
    window.resultAssessment.clear();window.resultAssessment.draw(info);await flush();
    const text=$("prod-assessment").textContent;
    assert.ok(text.includes("射线间距偏大")&&text.includes(adjusted?"未平差版约 1 m":"平差版约 1 m"),text);
    assert.equal(text.includes("未平差版约"),adjusted,text);
    assert.ok(text.includes(adjusted?"查看未平差版":"查看平差版"),text);
    select.replaceChildren(new Option("本版","A"));select.value="A";
    if(!adjusted){
      const pending=deferred(),errors=[];
      const revision=current.revision;
      current.revision=info.revision;
      let calls=0;
      window.productionUI={prepareBundleTrial:()=>{calls++;return pending.promise;}};
      global.fail=e=>errors.push(e.message);
      global.api=async()=>({...info,attempt:null,updated_at:null,run:"A",version:"c".repeat(64),products:[product]});
      window.resultAssessment.clear();window.resultAssessment.draw(info);await flush();
      const prepare=$("prod-assessment").querySelectorAll("button").find(b=>b.textContent==="准备平差试验");
      const request=prepare.click();assert.ok(prepare.disabled);prepare.click();assert.equal(calls,1);
      pending.reject(Error("输入已变化"));await request;
      assert.deepEqual(errors,["输入已变化"]);assert.ok(!prepare.disabled);
      window.productionUI.prepareBundleTrial=async()=>{calls++;};
      await prepare.click();assert.equal(calls,2);assert.ok(!prepare.disabled);
      current.revision=revision;
    }
  }
  // A second inspection may finish while the original product stays open.
  document.querySelectorAll=()=>[];
  require("../planetary_workbench/web/targets.js");
  require("../planetary_workbench/web/height_check.js");
  // A newer mismatched grid or stale result must not hide the actual verified peer.
  {
    const menu=$("prod-runs"),panel=$("prod-assessment"),hits=[],opened=[];
    const option=(value,key,adjusted=true)=>Object.assign(new Option(value,value),{
      dataset:{status:"succeeded",stereoPair:key,stereoBundle:String(adjusted)}});
    const id=k=>k.repeat(32),older=id("2"),newer=id("3"),legacy=id("4");
    menu.replaceChildren(option("A","pair:grid5",false),option(id("1"),"pair:grid8"),
      option(legacy,"pair"),option(newer,"pair:grid5"),option(older,"pair:grid5"));
    const info={...data,snapshot:{options:{bundle:false}}};
    const product={id:"dem",name:"DEM",label:"高程",spacing:5,kind:"dem",sha256,
      status:"统计范围内均有值",warnings:[],findings:[],basis:{valid:6},counts:{valid:6,area:6,missing:0},
      inspection:{records:0,usable:0},measurements:{point_mean_m:3.5},geometry:{
        adjusted:false,review:true,count:90,median_m:3.516,pixel_m:1,peer:{id:older,adjusted:true,count:90,median_m:1}}};
    const source=key=>({id:id(key),plan:key.repeat(64),table:id(key)+"1".repeat(32),version:id(key)+"7".repeat(32)});
    const h=product.geometry.heights={before:source("a"),after:source("b"),
      common:3,count:4,orbits:1,better:1,worse:2,before_m:1,after_m:2,diameter_m:0};
    let changed=false;
    product.inspection={records:1,usable:1,sample:{status:"tuning",comparison_only:true,id:h.before.id,
      n:3,total:4,groups:2,rmse:1,diameter_m:0,sampling_source:"matched"}};
    const add=(rid,parent)=>menu.add(Object.assign(new Option("检验",rid),{dataset:{
      title:"检验",heightParent:parent,status:"succeeded",heightSampling:"same",heightSource:"matched",heightDiameter:"0"}}));
    add(h.before.id,"A");
    global.api=async(url,m,body)=>{
      if(!body){
        const rid=url.split("/").at(-1),before=rid===h.before.id,which=before?h.before:h.after;
        return {...run(rid),hash:which.plan,status:"succeeded",
          completed:[{kind:"height_check",id:"residuals",files:[{role:"spots",sha256:changed&&!before?"f".repeat(64):which.table}]}],
          snapshot:{laser:{comparison_only:true},
            options:{parent_id:before?"A":older,step_id:"dem"}}};
      }
      hits.push(body.assessment.stereo_peer);
      return {...info,attempt:null,updated_at:null,run:"A",version:"c".repeat(64),products:[product]};
    };
    window.productionUI={showRun:async rid=>opened.push(rid)};
    global.fail=assert.fail;
    window.resultAssessment.clear();window.resultAssessment.draw(info);await flush();
    assert.deepEqual(hits,[[newer,older,legacy]]);
    assert.ok(panel.textContent.includes(older.slice(0,8)));
    assert.doesNotMatch(panel.textContent,/查看同点高差/);
    add(h.after.id,older);
    window.resultAssessment.draw(info);await flush();
    assert.deepEqual(hits[1],[newer,older,legacy]);
    const compare=panel.querySelectorAll("button").find(b=>b.textContent==="查看同点高差");
    assert.ok(compare);
    const original=window.resultView,calls=[];
    assert.match(panel.textContent,/单轨同点高差 RMSE 1 → 2 m/);
    window.resultView={show:async(a,layer,_,b,pin)=>calls.push([a.id,layer,b,pin])};
    document.querySelector=()=>null;
    await compare.click();
    assert.deepEqual(calls,[[h.before.id,"residuals/product",h.after.id,{before:h.before.version,after:h.after.version}]]);
    const errors=[];global.fail=e=>errors.push(e.message);changed=true;
    await compare.click();assert.equal(calls.length,1);assert.equal(errors.length,1);assert.match(errors[0],/已变化/);
    global.fail=assert.fail;
    window.resultView=original;
    const go=panel.querySelectorAll("button").find(b=>b.textContent==="查看平差版");
    go.click();assert.deepEqual(opened,[older]);
    menu.options.find(o=>o.value===older).dataset.status="failed";
    go.click();assert.deepEqual(opened,[older]);
    window.resultAssessment.draw(info);await flush();
    assert.deepEqual(hits[2],[newer,legacy]);
    assert.doesNotMatch(panel.textContent,/查看平差版/);
    for(const k of "56789")menu.add(option(id(k),"pair:grid5"));
    window.resultAssessment.draw(info);await flush();
    assert.deepEqual(hits[3],[newer,id("5"),id("6"),id("7")]);
    const oldRevision=current.revision;
    current.revision=info.revision;
    window.productionUI.prepareBundleTrial=async()=>assert.fail("do not offer to repeat production");
    const redraw=async()=>{window.resultAssessment.clear();window.resultAssessment.draw(info);await flush();};
    delete product.geometry.peer;
    delete product.geometry.heights;
    await redraw();
    assert.match(panel.textContent,/仅核对前 4 个候选版本/);
    assert.doesNotMatch(panel.textContent,/准备平差试验|先做小范围/);
    menu.replaceChildren(...menu.options.filter(o=>![id("6"),id("7"),id("8"),id("9")].includes(o.value)));
    product.geometry.peer={id:newer,adjusted:true,count:90,median_m:1};
    for(const records of [1,2]){
      product.inspection.records=records;
      product.inspection.usable=records;
      if(records===2)delete product.inspection.sample;
      await redraw();
      assert.doesNotMatch(panel.textContent,/仅核对前 4|查看同点高差|高程仍需单独检验/);
      assert.match(panel.textContent,/查看检验记录.*查看检验.*同点对照/);
      assert.ok(panel.querySelectorAll("button").some(b=>b.textContent==="查看检验记录"));
    }
    current.revision=oldRevision;
    menu.replaceChildren(new Option("本版","A"));
    window.resultAssessment.clear();
  }
  const checks=$("tg-report"),panel=$("prod-assessment"),opened=[];
  global.fail=assert.fail;
  window.productionUI={showRun:async id=>opened.push(id)};
  const item={id:"dem",kind:"dem",name:"DEM",sha256,warnings:[],findings:[],basis:{valid:6},
    counts:{valid:6,area:6,missing:0},status:"高差受单点影响较大",spacing:4,label:"地形"};
  const base={step:"dem",label:"地形",date:"2026-12-28",n:20,total:20,orbits:1,rmse:4.1231,
    status:"tuning",comparison_only:true,diameter_m:0,sampling_source:"matched",
    tendency:{title:"样本处 DEM 平均低 4 m"},peak:{magnitude:5,share:.0735}};
  const sample={...base,id:"a".repeat(32),groups:1};
  const inspection={records:3,usable:3,comparisons:3,trends:2,single_track:true,concentrated:1};
  const later={...base,id:"b".repeat(32),diameter_m:5,rmse:3.3541,tendency:null,peak:{magnitude:15,share:1}};
  const records={vertical:[{...base,id:"c".repeat(32),step:"other",stats_conflict:true,rmse:null},sample,
      {...base,id:"f".repeat(32)},later],planar:[],unavailable_vertical:[{step:"dem",id:"d".repeat(32)}]};
  const pending=deferred();
  let requests=0;
  const result=q=>({...data,attempt:null,updated_at:null,run:"A",version:"c".repeat(64),products:[{...item,inspection:q}]});
  global.api=async(url,m,query)=>!query.assessment?records:++requests===1?pending.promise:result(inspection);
  const draw=async()=>{
    window.targetsUI.drawReport(null,data);
    const check=checks.children.find(c=>c.id==="tg-review");
    check.isConnected=true;dom.set("tg-review",check);
    window.resultAssessment.draw(data);await flush();
  };
  const addRun=(id,parent,algorithm)=>{
    const o=new Option("检验",id);
    Object.assign(o.dataset,{heightParent:parent,status:"succeeded",heightAlgorithm:algorithm});
    $("prod-runs").add(o);
  };
  window.resultAssessment.clear();
  addRun(sample.id,"A","a".repeat(64));await draw();
  addRun("other","B","x".repeat(64));await draw();
  assert.equal(requests,1);
  addRun(later.id,"A","b".repeat(64));await draw();
  pending.resolve(result({records:1,usable:1,sample}));await flush();
  assert.equal(requests,2);
  assert.match(panel.textContent,/1\/3 份检验受单点影响较大/);
  assert.doesNotMatch(panel.textContent,/平均低 4 m/);
  const review=async()=>{panel.nested.find(b=>b.textContent==="查看检验记录").click();await flush();};
  await review();
  const rows=checks.children.at(-1).children;
  assert.match(rows[0].textContent,/4 份检验.*另 1 份待核实/);
  assert.match(rows[1].textContent,/bbbbbbbb.*直径 5 m.*1 轨.*单点占高差平方和 100%.*算法标识 bbbbbbbb/);
  assert.match(rows[2].textContent,/dddddddd.*排除/);
  assert.doesNotMatch(rows[2].textContent,/带入质检报告/);
  assert.match(rows[3].textContent,/中心取样.*样本处 DEM 平均低 4 m/);
  assert.match(rows[5].textContent,/展开其余 1 份检验.*cccccccc/);
  assert.doesNotMatch(rows[5].textContent,/RMSE|平均低|最大绝对高差|1 轨|带入质检报告/);
  rows[1].children[1].click();rows[2].children[1].click();
  assert.deepEqual(opened,[later.id,"d".repeat(32)]);
  await draw();assert.equal(requests,2);assert.equal(checks.children.at(-1).children,rows);
  // Completed DEM steps can be checked in a partial run, without offering a new export.
  window.targetsUI.drawReport(null,{...data,status:"partial"});
  const partial=checks.children.find(c=>c.id==="tg-review");
  partial.isConnected=true;await partial.click();
  assert.match(checks.textContent,/直径 5 m.*查看检验/);
  assert.doesNotMatch(checks.textContent,/带入质检报告|检查高程/);
  // A failed inspection is distinct from never having run one.
  records.vertical=[];item.status="依据不全";
  global.api=async(url,m,q)=>q.assessment?result({records:0,usable:0,incomplete:true}):records;
  window.resultAssessment.clear();await draw();await review();
  assert.match(panel.textContent,/高程检验待核对/);
  assert.doesNotMatch(panel.textContent,/未找到匹配/);
  assert.match(checks.textContent,/暂不可用.*dddddddd/);
  // A changed child menu cannot start a request for an empty product picker.
  const invalid={...data,invalid_steps:{dem:"原件缺失"}};
  let emptyCalls=0;
  global.api=async()=>{emptyCalls++;throw Error("意外的空诊断");};
  window.resultAssessment.draw(invalid);
  addRun("new-inspection","A","z".repeat(64));
  window.resultAssessment.draw(invalid);await flush();
  assert.equal(emptyCalls,0);assert.match(panel.textContent,/成果或上游文件已失效/);
}
viewChecks().then(productChecks).then(seriesChecks).then(flagChecks).then(planarChecks).then(deliveryChecks).then(heightDeliveryChecks).then(primaryHeightDeliveryChecks).then(assessmentChecks).then(()=>console.log("成果切层、多版对照、标记查找、复查与交付恢复离线检查通过。"))
  .catch(error=>{console.error(error);process.exitCode=1;});
