"use strict";
const assert=require("node:assert/strict");
const {inside,filtered,fileCount,workspace,batchRate,routeInfo}=require("../planetary_workbench/web/callisto.js");
const scenes=require("../planetary_workbench/resources/callisto-ssi-v1.json").map(r=>({...r,e:(360-r.w)%360}));
for(const [q,limit,n,files] of [
  ["",0,196,280],["",100,47,79],["30CSSTEREO",0,7,13],["30CSSTEREO01",0,6,11],
  ["30c0013",0,1,3],["06051453.52",0,1,1],["2900R.IMG",0,4,4]
]){
  const items=filtered(scenes,{q,limit});
  assert.equal(items.length,n,q);
  if(q==="2900R.IMG")assert.equal(items.flatMap(r=>r.files).filter(f=>f.endsWith("2900r.img")).length,files);
  else assert.equal(fileCount(items),files,q);
}
const bounds={west:175,east:-170,north:30,south:-10};
for(const e of [180,-180,175,190])assert(inside({e,y:30},bounds));
for(const e of [0,174.9,190.01,undefined])assert(!inside({e,y:0},bounds));
assert(!inside({e:180,y:-10.01},bounds));
assert(inside({e:-180,y:0},{...bounds,east:180}));
assert(inside({e:359,y:0},{...bounds,west:-3,east:1}));
const a=workspace(),b=workspace();
a.picks.add("30C0013");a.camera.mag=4;a.limit=100;
a.network="system";assert.equal(b.network,"direct");
assert.equal(b.picks.size,0);assert.equal(b.camera.mag,1);assert.equal(b.limit,0);
assert.deepEqual(filtered([{x:100.0001,z:99},{x:99,z:null},{x:100,z:100}],a),[{x:100,z:100}]);
const queued={status:"pending",downloaded_bytes:0};
const small={status:"completed",downloaded_bytes:819200};
const cached={...small,reused:true};
const active={status:"downloading",downloaded_bytes:204800};
const job={id:"ssi",mode:"download",attempts:1,status:"running",files:[active,active,queued]};
const samples=[];
const rate=(ms,change)=>batchRate({...job,...change},samples,ms);
assert.equal(rate(0,{status:"queued",files:[queued,queued,queued]}),"");
assert.equal(rate(1600,{}),"并行下载 2 个文件 · 近期均速 250.0 KiB/s");
// 整份文件在两次轮询之间完成。复用文件不计入传输量。
assert.equal(rate(3200,{files:[small,cached,queued]}),"近期均速 250.0 KiB/s");
assert.equal(rate(4800,{files:[small,cached,{...active,status:"checking"}]}),"");
assert.equal(rate(6400,{request:"pause"}),"");
assert.equal(rate(8000,{status:"paused"}),"");
const resumed={attempts:2,files:[{...active,downloaded_bytes:409600,resumed_bytes:409600}]};
assert.equal(rate(9000,resumed),"");
assert.equal(rate(10600,{...resumed,files:[{...active,downloaded_bytes:614400,resumed_bytes:409600}]}),"近期均速 125.0 KiB/s");
assert.equal(rate(12200,{...resumed,id:"other",files:[active]}),"");
assert.equal(rate(22000,{...resumed,id:"other",files:[{...active,downloaded_bytes:819200}]}),"");
assert.equal(rate(23600,{mode:"verify"}),"");
const range={...active,range_connections:6,stream_speed:3145728,stream_sampled_at:24};
assert.equal(rate(24000,{files:[range]}),"6 个连接 · 分段均速 3.0 MiB/s");
assert.equal(rate(31000,{files:[range]}),"6 个连接");
const done={status:"completed",files:[small,cached],created_at:"2026-12-29T01:00:00.100000+00:00",updated_at:"2026-12-29T01:00:04.100000+00:00"};
assert.equal(rate(32000,done),"批次均速 200.0 KiB/s");
for(const patch of [{attempts:2},{files:[cached]},{mode:"verify"},{updated_at:done.created_at},{files:[{...small,resumed_bytes:1}]}])
  assert.equal(rate(32000,{...done,...patch}),"");
const direct={...job,network:"direct",live_controls:true,files:[
  {...active,network_device:"wlan0"},{...active,network_device:"wlan0"},{...cached,network_device:"old"}
]};
assert.equal(routeInfo(direct).text,"下载线路 · 直连（不走 VPN） · 网卡 wlan0");
assert.equal(routeInfo(direct).switchTo,"system");
assert.equal(routeInfo({...direct,network:"system"}).text,"下载线路 · 跟随系统（可能走 VPN）");
assert.equal(routeInfo({...direct,network:"system"}).switchTo,"direct");
assert.equal(routeInfo(job).current,"system"); // 旧批次没有显式线路。
assert.equal(routeInfo(job).switchTo,null);
for(const status of ["cancelled","failed","interrupted","paused"]){
  const r=routeInfo({...direct,status});
  assert.equal(r.choose,true);assert.equal(r.current,"direct");assert.equal(r.switchTo,null);
}
for(const change of [{status:"queued"},{status:"completed"},{mode:"verify"},{request:"cancel"},{request:"pause"},{request:"switch:system"}]){
  const r=routeInfo({...direct,...change});
  assert.equal(r.choose,false);assert.equal(r.switchTo,null);
}
assert.match(routeInfo({...direct,request:"switch:system"}).text,/正在切换至跟随系统（可能走 VPN）/);
assert.equal(batchRate(direct,samples,33000),"并行下载 2 个文件");
assert.equal(batchRate({...direct,request:"switch:system"},samples,34600),"");
assert.equal(batchRate({...direct,network:"system",files:[active]},samples,36200),"");
console.log("木卫四目录、跨缝、任务隔离、并行传输、批次速率与下载线路测试通过");
