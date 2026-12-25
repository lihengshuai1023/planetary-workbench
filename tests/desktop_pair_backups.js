(async()=>{
  const f=window.archiveFixture,state=window.archiveTest={},el=k=>$("pr-"+k);
  function check(v,msg){if(!v)throw Error(msg+" · "+el("feedback").textContent+" · "+el("message").textContent);}
  async function until(fn,msg){for(let i=0;i<120;i++){if(fn())return;await new Promise(r=>setTimeout(r,50));}check(false,msg);}
  try{
    await openTask(f.task);
    await window.productionUI.useSolution(f.derived.map(c=>c.image_id),"multi",{id:"synthetic-cameras"},f.derived,null,3);
    check($("prod-pair-totals").textContent.includes("主像对 1 · 备用 1")&&$("prod-pair-batch").textContent.includes("76.5%"),"相机初始化后没有恢复已保存的主备分组");
    window.cameraReview.open({batch:[],ref:{id:"synthetic-cameras"},cameras:f.cameras,preferences:{revision:current.revision,options:f.opts}},r=>state.pairs=r.pairs);
    el("run").click();
    await until(()=>!el("run").disabled&&el("details").querySelector("input[data-standby]"),"未能查看备选");
    const box=el("details").querySelector("input[data-standby]");
    const below=box.closest(".ef-row").querySelector("input[type=number]");
    const outage=box.closest(".ef-row").querySelector(".sm-outage");
    outage.querySelector("summary").click();
    check(outage.open&&outage.textContent.includes("无法补救")&&outage.textContent.includes("单独启用"),"相机复核未区分共享与非共享端");
    check(box.checked&&below.valueAsNumber===76.5,"未保留在线门槛");
    box.click();check(el("apply").textContent.includes("1 对"),"应能取消备用");
    box.click();
    below.value="101";below.dispatchEvent(new Event("input"));
    check(el("apply").disabled,"门槛异常不能继续");
    below.value="61";below.dispatchEvent(new Event("input"));
    check(!el("apply").disabled,"改正后不能继续");
    el("apply").click();
    await until(()=>state.pairs,"未带入像对");
    check(state.pairs.length===2&&state.pairs[1].backup_for===0&&state.pairs[1].backup_below===61,"备用门槛或分组未带入");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  state.done=true;
})();
