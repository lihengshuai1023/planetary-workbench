// Offline view-state tests. No file chooser, browser, transfer, or live service.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const js=name=>fs.readFileSync("planetary_workbench/web/"+name+".js","utf8");
const slice=(file,begin,end)=>{
  const src=js(file),i=src.indexOf(begin),j=src.indexOf(end,i);
  assert.ok(i>=0&&j>i, file);
  return src.slice(i,j);
};
const inputs={};
const $=id=>inputs[id]??={classList:{toggle(){}},value:"",textContent:""};
const ctx=vm.createContext({$,workspace:{dataset:{view:"input-panel"}},deck:{dataset:{}},catalogPage:{total:3,hasFootprints:false}});
vm.runInContext(slice("app","function pathHint","function offerPathExample"),ctx);
assert.equal(ctx.pathHint("/data/中文 路径/含'引号.tif"),"");
assert.match(ctx.pathHint('"/data/中文 路径/a.tif"'),/引号/);
assert.match(ctx.pathHint("~/data/test.tif"),/绝对路径/);
vm.runInContext(slice("workbench","let preferLocalList=","const expansion=")+
  'function expand(view,remember){deck.dataset.focus=view;if(remember)preferLocalList=view==="list";}',ctx);
ctx.localLayout();
assert.equal(ctx.deck.dataset.focus,"list");
ctx.catalogPage.hasFootprints=true;
ctx.localLayout();
assert.equal(ctx.deck.dataset.focus,"");
ctx.expand("",true);
ctx.catalogPage.hasFootprints=false;
ctx.localLayout();
assert.equal(ctx.deck.dataset.focus,"");
ctx.expand("list",true);
ctx.catalogPage.hasFootprints=true;
ctx.localLayout();
assert.equal(ctx.deck.dataset.focus,"list");
ctx.running=false;
vm.runInContext(slice("setup","let environment=null","function stop()"),ctx);
const report={selected_prefix:"/example",setup:{needs_setup:true,components:[
  {id:"science",missing:["OpenCV"]},{id:"asp",missing:["point2dem"]}]},
  tools:[],auxiliary:[{name:"ISISDATA",exists:false}]};
const state=()=>$("prod-requirements").textContent+" "+$("prod-requirements-detail").textContent;
$("prod-mode").value="mosaic";
ctx.badge(report);
assert.ok($("environment-note").hidden);
assert.match(state(),/GDAL.*待检查/);
assert.doesNotMatch(state(),/ISIS|ASP|OpenCV/);
ctx.requirements({snapshot:{steps:[{tools:["python"]}],environment:{tools:{python:{}}}},blockers:[]});
assert.match(state(),/GDAL 头部读取通过/);
$("prod-mode").value="dem";ctx.requirements();
assert.match(state(),/ISISDATA/);
assert.match(state(),/缺少 point2dem/);
assert.doesNotMatch(state(),/头部读取通过/);
$("prod-mode").value="mosaic";
ctx.requirements(null,"处理环境没有可用的 GDAL 检查器");
assert.match(state(),/没有可用的 GDAL/);
ctx.requirements();
assert.doesNotMatch(state(),/没有可用的 GDAL/);
console.log("Local paths, manual layout and mode-specific requirements passed");
