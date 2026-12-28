(async()=>{
  const f=window.archiveFixture,state=window.archiveTest={},el=k=>$("pr-"+k);
  function check(v,msg){if(!v)throw Error(msg+" · "+el("feedback").textContent+" · "+el("message").textContent);}
  async function until(fn,msg){for(let i=0;i<120;i++){if(fn())return;await new Promise(r=>setTimeout(r,50));}check(false,msg);}
  try{
    await openTask(f.task);
    await window.productionUI.useSolution(f.derived.map(c=>c.image_id),"multi",{id:"synthetic-cameras"},f.derived,null,3);
    check($("prod-pair-totals").textContent.includes("主像对 1 · 备用 1")&&$("prod-pair-batch").textContent.includes("76.5%"),"相机初始化后没有恢复已保存的主备分组");
    const method=$("prod-pair-batch").querySelector("select[aria-label='第 2 对正式匹配算法']");
    method.value="asp_mgm";method.dispatchEvent(new Event("change"));
    const limit=$("prod-pair-max_p95_m");
    limit.value="1.4";limit.dispatchEvent(new Event("input"));
    $("prod-trial").click();
    check(!$("prod-trial").disabled&&$("prod-zone").value==="center","多像对未切到小窗模式");
    $("prod-trial-pairs").value="2";
    const opts={pairs:[{},{}],pair_methods:[null,"asp_mgm"]};
    window.trialsUI.options(opts);
    check(!opts.pair_methods&&opts.trial_pairs.join(",")==="1"&&opts.trial.methods.length,"备用试验范围和正式参数未分离");
    const zone=$("prod-zone"),multi={pairs:opts.pairs};
    zone.value="many";zone.dispatchEvent(new Event("change"));
    check(!$("prod-trial-zones").hidden&&$("prod-try-zone-center").checked&&$("prod-try-zone-weak").checked,"未显示多窗位置");
    $("prod-try-zone-flat").click();
    check(!$("prod-reference").hidden,"未提示绑定坡度试验参考地形");
    window.trialsUI.options(multi);
    check(multi.trial.zones.join(",")==="center,flat,weak"&&multi.trial_pairs.join(",")==="1"&&
      multi.trial.methods.join(",")===opts.trial.methods.join(","),"试窗、方法或备用试验范围未保留");
    zone.value="center";zone.dispatchEvent(new Event("change"));
    check($("prod-trial-zones").hidden&&$("prod-reference").hidden,"切回单窗仍要求参考地形");
    $("prod-trial").click();
    check(limit.value==="1.4"&&method.value==="asp_mgm","试验切换后丢失正式方法或备用门槛");
    const run={id:$("prod-runs").value,task_id:current.id,revision:current.revision,current_revision:current.revision,
      snapshot:{images:f.derived,options:opts},invalid_steps:{},completed:[],trial_comparison:{
      groups:[{pair:{number:2,indices:[0,1]},method:"asp_mgm",ranking:[{method:"asp_mgm"},{method:"asp_bm"}],records:[],errors:[]}]}};
    let applied;
    window.trialsUI.compare(run,false,(_,keys,action)=>{applied={keys,action};});
    const panel=$("prod-compare"), override=panel.querySelector("select");
    check(override.value==="asp_mgm","未显示逐对推荐");
    override.value="asp_bm";override.dispatchEvent(new Event("change"));
    panel.querySelector("button").click();
    check(applied.action==="formal"&&applied.keys[0]===null&&applied.keys[1]==="asp_bm","逐对采用不应覆盖未试验的主对");
    const transfer=panel.querySelector("button");
    await until(()=>!transfer.disabled,"逐对参数提交后未恢复");
    override.value="keep";override.dispatchEvent(new Event("change"));
    check(transfer.disabled,"全部保留时无需重复带入");
    override.value="";override.dispatchEvent(new Event("change"));
    check(!transfer.disabled,"明确改为统一设置应该允许带入");
    transfer.click();
    check(applied.action==="formal"&&applied.keys[0]===null&&applied.keys[1]==="","明确要求沿用统一方法应区别于保留原参数");
    await until(()=>!transfer.disabled,"统一参数提交后未恢复");
    window.trialsUI.compare({},false);
    window.cameraReview.open({batch:[],ref:{id:"synthetic-cameras"},cameras:f.cameras,preferences:{revision:current.revision,options:f.opts}},r=>state.pairs=r.pairs);
    el("run").click();
    await until(()=>!el("run").disabled&&el("details").querySelector("input[data-standby]"),"未能查看备选");
    const box=el("details").querySelector("input[data-standby]");
    box.closest("details").open=true;
    const below=box.closest(".ef-row").querySelector("input[type=number]");
    const outage=box.closest(".ef-row").querySelector(".sm-outage");
    outage.querySelector("summary").click();
    check(outage.open&&outage.textContent.includes("无法补救")&&outage.textContent.includes("单独启用"),"相机复核未区分共享与非共享端");
    check(box.checked&&below.valueAsNumber===76.5,"未保留在线门槛");
    const delta=el("comparison");
    check(delta.textContent.includes("在线选片 v3")&&delta.textContent.includes("预计覆盖")&&delta.textContent.includes("主对 1 → 1"),"没有对比主对和预计覆盖");
    const origin=box.closest(".ef-row").querySelector(".pr-threshold");
    check(origin.textContent.includes("在线方案 v3 76.5%"),"没有说明门槛来源");
    box.click();check(el("apply").textContent.includes("1 对"),"应能取消备用");
    check(delta.textContent.includes("备用 1 → 0"),"取消后仍显示沿用备用");
    box.click();
    below.value="101";below.dispatchEvent(new Event("input"));
    check(el("apply").disabled&&origin.textContent.includes("0–100%"),"门槛异常不能继续");
    below.value="61";below.dispatchEvent(new Event("input"));
    check(!el("apply").disabled,"改正后不能继续");
    check(origin.textContent.includes("76.5% → 61%")&&delta.textContent.includes("门槛调整 1 处"),"没有标明复核后门槛变化");
    el("apply").click();
    await until(()=>state.pairs,"未带入像对");
    check(state.pairs.length===2&&state.pairs[1].backup_for===0&&state.pairs[1].backup_below===61,"备用门槛或分组未带入");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  state.done=true;
})();
