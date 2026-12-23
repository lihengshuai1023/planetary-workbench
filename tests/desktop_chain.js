(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const q=selector=>document.querySelector(selector),qa=s=>Array.from(document.querySelectorAll(s));
  const failed=msg=>{throw Error(msg+" "+["cc-hint","cq-description","cq-alert","cq-message","tf-message","status"].map(k=>$(k)?.textContent).join(" / "));};
  const check=(value,msg)=>{if(!value)failed(msg);};
  async function wait(test,msg){
    t.stage=msg;
    for(let i=0;i<450;i++){if(test())return;await delay(60);}
    failed(msg);
  }
  function change(k,v){
    $(k).value=String(v);
    for(const name of ["input","change"])$(k).dispatchEvent(new Event(name,{bubbles:true}));
  }
  async function snap(name){
    check($("cc-dialog").scrollWidth<=$("cc-dialog").clientWidth+2,name+" 溢出");
    if(!f.snapshots)return;
    await delay(250);t.capture=name;await wait(()=>!t.capture,"截图 "+name);
  }
  let order="";
  try{
    await openTask(f.task);
    if(f.replacement)window.computeUI.add("production",f.replacement);
    else{
    await window.productionUI.showRun(f.id);
    await wait(()=>$("tf-open"),"打开两对融合结果");
    $("tf-open").click();
    change("tf-conflict_m",11.14);
    $("tf-check").click();
    await wait(()=>!$("tf-queue").disabled,"检查方案");
    $("tf-queue").click();
    }
    await wait(()=>$("cq-val-priority"),"加入队列设置");
    $("cq-ok").click();
    await wait(()=>$("cq-title").textContent.includes("已加入"),"保存到队列");
    $("cq-ok").click();
    await wait(()=>q(".cq-row [data-act=chain]"),"配置接续生产");
    check(!$("tf-dialog").open,"旧配置遮挡");
    const target=qa(".cq-row").find(i=>i.querySelector("[data-state=held]")&&i.querySelector("[data-act=chain]"));
    order=target.dataset.id;
    const row=()=>q('.cq-row[data-id="'+order+'"]');
    row().querySelector("[data-act=chain]").click();
    await wait(()=>$("cc-resolution_m"),"自动正射和融合参数");
    change("cc-end",1);
    check($("cc-section-1").hidden,"不需要的接续步骤");
    if(f.replacement){
      check(!$("cc-presets").hidden&&+$("cc-maximum_sigma").value===10&&+$("cc-position_sigma").value===.5,"未带入本次几何复核设置");
      const option=[...$("cc-versions").options].find(o=>o.text.startsWith(f.source.slice(0,8)));
      check(option,"历史 DOM 路线缺失");
      change("cc-versions",option.value);
      check(+$("cc-resolution_m").value!==2,"选择列表不应直接改写");
      change("cc-coverage",85);
      $("cc-load").click();
      check(+$("cc-end").value===3&&+$("cc-resolution_m").value===2&&+$("cc-coverage").value===85,"接续范围或门槛被改写");
      check(+$("cc-conflict_m").value===10&&+$("cc-trace_m").value===120&&$("cc-surface").value==="stereo","历史参数未载入");
      check($("cc-blend").value==="multiscale"&&$("cc-save").disabled,"需再次核对接续方案");
      await snap("chain-version");
    }else{
      check($("cc-presets").hidden,"普通方案不应出现换相机参数");
      change("cc-end",2);change("cc-resolution_m",4);change("cc-coverage",50);
      change("cc-trace_m",100);change("cc-blend","best");
    }
    await snap("chain-edit");
    $("cc-check").click();
    await wait(()=>!$("cc-save").disabled,"检查接续");
    change("cc-coverage",55);
    check($("cc-save").disabled,"修改门槛应重新检查");
    $("cc-check").click();
    await wait(()=>!$("cc-save").disabled,"复核调整");
    $("cc-dialog").scrollTop=9999;
    await snap("chain-review");
    $("cc-save").click();
    await wait(()=>row()?.innerText.includes("DOM 择优融合"),"保存接续关系");
    row().querySelector("[data-act=chain]").click();
    await wait(()=>$("cc-coverage")?.value==="55"&&!$("cc-clear").hidden,"重开保留参数");
    check($("cc-blend").value===(f.replacement?"multiscale":"best"),"融合参数未保留");
    if(f.replacement){
      change("cc-resolution_m",3);
      change("cc-versions","");
      $("cc-load").click();
      check(+$("cc-resolution_m").value===2&&+$("cc-coverage").value===55,"未恢复已保存的接续方案");
    }
    $("cc-clear").click();
    await wait(()=>!$("cc-dialog").open&&!row()?.querySelector(".cq-next"),"取消接续");
    row().querySelector("[data-act=remove]").click();$("cq-ok").click();
    await wait(()=>!row(),"移除测试待启动项");
    t.ok=true;
  }catch(error){t.error=error.message;t.stack=error.stack;}
  t.order=order;t.done=true;
})();void 0;
