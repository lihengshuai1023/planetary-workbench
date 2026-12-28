"use strict";
const assert=require("node:assert/strict");
// 只模拟表单与请求。保留目标弹窗、预设切换、跨任务和报告的实际逻辑。
const elements=new Map(),buttons=[],errors=[],messages=[],calls=[],gridCalls=[];
class El{
  constructor(tag="div",text="",cls=""){Object.assign(this,{tag,textContent:text,className:cls,open:false,hidden:false,dataset:{},children:[],value:"",defaultValue:"",checked:false,defaultChecked:false,readOnly:false,disabled:false,validity:{valid:true},isConnected:true});}
  get childElementCount(){return this.children.length;}
  get valueAsNumber(){return this.value===""?NaN:Number(this.value);}
  showModal(){this.open=true;}
  close(){this.open=false;}
  replaceChildren(...children){this.children=children;}
  append(...children){this.children.push(...children);}
  prepend(...children){this.children.unshift(...children);}
  addEventListener(k,v){this["on"+k]=v;}
  querySelector(){return this;}
  querySelectorAll(){return [...elements].filter(([key])=>key.startsWith("tg-")).map(([,v])=>v);}
  focus(){}
  setAttribute(){}
  reportValidity(){return this.validity.valid;}
}
global.$=id=>{if(!elements.has(id))elements.set(id,new El());return elements.get(id);};
let invalidations=0;
global.onlineSession='A1';
global.window={productionUI:{syncGrid:value=>gridCalls.push(value),invalidate(){}},selectionUI:{goalsChanged(){invalidations++;}}};
global.document={querySelectorAll:()=>buttons};
global.Option=class{constructor(title,key){this.title=title;this.value=key;}};
global.current={id:"a"};
global.fail=e=>errors.push(e.message);
global.status=s=>messages.push(s);
global.node=(...args)=>new El(...args);
global.api=(url,method="GET",payload)=>new Promise((resolve,reject)=>calls.push({url,method,payload,resolve,reject}));
for(const id of ["prod-targets","sm-targets"])buttons.push($(id));
const defaults={target:"100",repeat:"1",budget:"",rmse:"5",spacing:"5"};
for(const [k,value] of Object.entries(defaults))$("sm-"+k).value=$("sm-"+k).defaultValue=value;
const base={preset:"standard",dem_m:10,dom_m:2,coverage:95,repeat:1,vertical_m:null,horizontal_m:null,max_gap_m2:null,budget:null,seconds_per_mpx:null,fills:[]};
const record=(version,settings=base)=>({version,settings,presets:{standard:{values:base,title:"标准生产"},precise:{values:{...base,preset:"precise",coverage:98,repeat:2},title:"高精度"}}});
require("../planetary_workbench/web/targets.js");
const ui=window.targetsUI;
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const currentSettings=()=>Object.fromEntries(Object.keys(defaults).map(k=>[k,String($("sm-"+k).value)]));
async function edit(data){
  const pending=open();calls.at(-1).resolve(data);await pending;
  assert.equal($("targets-dialog").open,true);
}
const open=()=>buttons[0].onclick();
const submit=()=>$("targets-form").onsubmit({preventDefault(){}});
async function load(id,data){current.id=id;const pending=ui.load(id);calls.at(-1).resolve(data);await pending;}
(async()=>{
  await load("a",record(0,null));
  $("smart-dialog").open=true;
  const prior={target:"79",repeat:"2",spacing:"4",rmse:"3",budget:"12.25"};
  for(const [k,v] of Object.entries(prior))$("sm-"+k).value=v;
  const start=calls.length;
  const first=open(),again=open();
  assert.equal(calls.length,start+1,"连点不应产生迟到的旧读请求");
  calls.at(-1).resolve(record(0,null));await Promise.all([first,again]);
  $("tg-budget").value="0";$("tg-max_gap_m2").value="0";$("tg-lola").checked=true;
  $("tg-vertical_m").value="8";$("tg-seconds_per_mpx").value="0.125";
  $("tg-preset").value="precise";$("tg-preset").onchange();
  $("targets-form").oninvalid({target:$("tg-seconds_per_mpx")});
  assert.equal($("tg-time").open,true);
  $("targets-form").validity.valid=false;submit();
  assert.equal(calls.length,start+1);
  $("targets-form").validity.valid=true;submit();submit();
  assert.equal(calls.length,start+2,"重复提交只写一次");
  const post=calls.at(-1),active=record(1,post.payload.settings);
  assert.equal(post.method,"POST");assert.equal(post.payload.version,0);
  assert.deepEqual(active.settings,{...base,preset:"precise",coverage:98,repeat:2,budget:0,
    max_gap_m2:0,vertical_m:8,seconds_per_mpx:.125,fills:["lola"]});
  post.resolve(active);await flush();
  assert.equal(invalidations,1);assert.equal(gridCalls.at(-1),true);
  assert.equal($("sm-target").readOnly,true);assert.equal($("sm-lola").disabled,true);
  assert.deepEqual(currentSettings(),{target:"98",repeat:"2",spacing:"10",rmse:"8",budget:"0"});
  await edit(active);submit();calls.at(-1).resolve(active);await flush();
  assert.equal(invalidations,1,"版本未变化应保留选片结果");
  await edit(active);$("tg-disable").onclick();
  assert.deepEqual(calls.at(-1).payload,{version:1,settings:null});
  calls.at(-1).resolve(record(2,null));await flush();
  assert.deepEqual(currentSettings(),prior);assert.equal($("sm-lola").checked,false);
  assert.equal($("sm-target").readOnly,false);assert.equal(invalidations,2);

  // 打开任务时的读取与用户点击共用一份响应，旧任务延迟写回不能关闭新任务或解除锁定。
  const loading=ui.load("a"),fromTask=calls.at(-1),opening=open();
  assert.equal(calls.at(-1),fromTask);fromTask.resolve(active);await Promise.all([loading,opening]);
  submit();const oldSave=calls.at(-1);
  onlineSession="B1";await load("b",record(0,null));
  assert.deepEqual(currentSettings(),defaults);assert.equal($("sm-lola").checked,false);
  assert.equal($("sm-lola").disabled,false);assert.equal($("sm-target").readOnly,false);
  await edit(record(0,null));
  $("tg-budget").value="12.5";submit();const newSave=calls.at(-1);
  assert.equal(newSave.url,"tasks/b/analysis/targets");assert.equal(newSave.payload.settings.budget,12500000);
  oldSave.reject(Error("旧任务冲突"));await flush();
  assert.equal($("tg-error").textContent,"");assert.equal($("tg-budget").disabled,true);
  newSave.reject(Error("本任务冲突"));await flush();
  assert.equal($("targets-dialog").open,true);assert.equal($("tg-budget").value,"12.5");
  assert.match($("tg-error").textContent,/本任务冲突/);
  $("tg-close").onclick();
  const late=open(),oldRead=calls.at(-1);
  await load("c",record(0,null));oldRead.reject(Error("旧任务读取失败"));await late;
  assert.deepEqual(errors,[]);assert.equal($("targets-dialog").open,false);
  await load("c",active);await load("c",record(2,null));
  assert.equal($("sm-repeat").readOnly,false);assert.equal(ui.saved(),null);
  buttons[1].closest=key=>key==="dialog"?$("smart-dialog"):null;
  const left=buttons[1].onclick({currentTarget:buttons[1]});
  $("smart-dialog").close();calls.at(-1).resolve(active);await left;
  assert.equal($("targets-dialog").open,false,"已经离开选片时不能弹出迟到的指标窗口");

  for(const mode of ["geometry","ortho","dom"]){
    const box=new El();
    ui.drawPlan(box,{options:{mode},budget:{},targets:active});
    assert.equal(box.children.some(row=>row.textContent.includes("最多覆盖 1 次")),mode!=="dom");
    assert.match(box.children.at(-1).textContent,/已填写实测速率/);
  }

  // 原值不达标时，显示不能先四舍五入成目标；缺失统计明确提示。
  const report={version:1,settings:{...base,coverage:100},results:[{id:"x",kind:"dem",label:"地形",spacing:10,
    basis:"stereo",spacing_ok:true,coverage:99.999999,repeat_coverage:99.999999,coverage_ok:false,completeness:null}]};
  ui.drawReport(report,null);
  const text=$("tg-report").children.map(row=>row.textContent).join(" ");
  assert.match(text,/<100%/);assert.match(text,/覆盖不足/);assert.match(text,/最终完整率 待核验/);
  ui.drawReport({...report,results:[]},{task_id:"c",id:"run",status:"succeeded",completed:[{id:"x",kind:"dem"}]});
  assert.match($("tg-report").children[0].textContent,/缺少有效覆盖统计/);
  $("prod-runs").value="run";
  const review=$("tg-report").children.find(c=>c.id==="tg-review").onclick();
  const sample={status:"tuning",step:"x",label:"DEM",date:"2026-01-01",n:20,total:20,rmse:6.02};
  calls.at(-1).resolve({vertical:[sample,{...sample,comparison_only:true},
    {...sample,comparison_only:true,status:"not_evaluated",n:0,rmse:null},{...sample,status:"dependent"}],planar:[]});
  await review;
  const rows=$("tg-report").children.at(-1).children;
  assert.match(rows[1].children[0].textContent,/调参验证/);
  assert.match(rows[2].children[0].textContent,/仅作高程对照/);
  assert.match(rows[3].children[0].textContent,/仅作高程对照 · 无有效样本/);
  assert.match(rows[4].children[0].textContent,/相关性未排除/);

  const mixed={task_id:"c",id:"run",hash:"new",status:"succeeded",
    completed:[{id:"x",kind:"dem"},{id:"ortho",kind:"ortho"}]};
  ui.drawReport(null,mixed);
  const show=$("tg-report").children.find(c=>c.id==="tg-review");
  const areaList=$("tg-report").children.at(-1);
  const records={vertical:[sample],planar:[{...sample,step:"ortho",label:"DOM",status:"tune"}],
    unavailable_planar:[{step:"ortho",label:"DOM",count:1}]};
  const openList=show.onclick();
  calls.at(-1).resolve(records);await openList;
  assert.match(areaList.children[1].textContent,/DOM.*1 份记录未能核实/);
  assert.equal(areaList.children[1].children.length,0);
  assert.match(areaList.children[2].children[0].textContent,/高程检验/);
  assert.match(areaList.children[3].children[0].textContent,/开发复核/);
  $("prod-refresh").onclick();
  assert.equal(areaList.children.length,0);
  const read=show.onclick(),slow=calls.at(-1);
  $("rv-dialog").onclose();
  assert.ok(!show.disabled);
  const fresh=show.onclick();
  calls.at(-1).resolve({...records,planar:[],unavailable_planar:[{step:"ortho",label:"DOM",count:null}]});
  await fresh;
  slow.resolve(records);await read;
  assert.match(areaList.children[1].textContent,/DOM.*索引无法读取/);
  assert.equal(areaList.children.length,3);
})().catch(error=>{console.error(error);process.exitCode=1;});
