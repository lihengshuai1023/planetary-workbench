(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const wait=delay=>new Promise(resolve=>setTimeout(resolve,delay));
  const el=key=>$("pr-"+key),prod=key=>$("prod-"+key);
  const check=(v,label)=>{if(!v)throw Error([label,el("feedback").textContent,el("message").textContent,prod("hint").textContent].join(" | "));};
  async function until(ready,label,n=240){
    for(let i=0;i<n;i++){if(ready())return;await wait(100);}
    check(false,label);
  }
  const change=(field,v)=>{field.value=v;field.dispatchEvent(new Event("input",{bubbles:true}));field.dispatchEvent(new Event("change"));};
  async function snap(name){
    await wait(360);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截取界面失败");}
  }
  const tr=()=>[...el("pairs").tBodies[0].rows];
  const run=async()=>{
    el("run").click();
    await until(()=>!el("run").disabled,"相机取样超时",f.height3?950:6000);
    check(!el("feedback").classList.contains("error"),"取样失败");
    check(!el("data").hidden,"复核后未显示结果");
  };
  try{
    await openTask(f.task);
    await window.productionUI.useSolution(f.ids,"multi",f.binding,f.cameras);
    await until(()=>prod("pair-review")&&!prod("pair-batch").hidden,"没有复核入口");
    prod("pair-review").scrollIntoView({block:"center"});
    await snap("review-input");
    prod("pair-review").click();
    await until(()=>$("pair-review").open,"复核窗口未打开");
    change(el("step"),"16");change(el("spacing"),"10");
    change(el("min_angle"),"65");el("geometry").open=false;el("run").click();
    check(el("geometry").open&&document.activeElement===el("max_angle")&&el("feedback").textContent.includes("交会角"),
      "门槛收起后，错误应直接定位到交会角");
    change(el("min_angle"),"10");change(el("mask"),"signal");change(el("rmse"),"10");
    check(el("accuracy").open&&el("mask").disabled&&el("mask").value==="texture","高程目标未展开精度条件");
    change(el("rmse"),"");
    check(!el("mask").disabled&&el("mask").value==="signal","清除高程目标未恢复成像要求");
    change(el("rmse"),"10");
    change(el("pixel_sigma"),".5");change(el("position_sigma"),".5");
    check(el("mask").disabled,"高程门槛应绑定纹理");
    await snap("review-options");
    if(f.height3){
      el("run").click();
      await until(()=>el("feedback").textContent.includes("推扫相机"),"没有进度");
      el("stop").click();
      await until(()=>!el("run").disabled,"停止没有结束");
      check(el("feedback").textContent.includes("停止")&&prod("pair-totals").textContent.includes("主像对 0"),"停止后未保留空分组");
    }
    await run();await snap("review-result");
    check(el("results").scrollWidth<=el("results").clientWidth+2,"结果面板溢出");
    check(el("pairs").tHead.textContent.includes("σ"),"已提供误差依据，应显示高程估算列");
    check(!!el("map").querySelector("canvas"),"没有结果地图");
    check(el("layers").querySelectorAll("input").length>=8,"图层或图例缺失");
    el("pairs").querySelectorAll("th button")[3].click();
    el("pairs").querySelectorAll("th button")[3].click();
    tr()[0].querySelector("button").click();
    await until(()=>!el("overview").hidden,"没有显示单对");
    check(el("summary").textContent.includes("交会角")&&el("caption").textContent.includes("＋"),"单对位置和信息");
    change(el("opacity"),45);el("fit").click();
    await snap("review-weak");
    el("overview").click();
    el("data").scrollIntoView({block:"start"});await snap("review-table");
    if(f.height3){
      check(tr().length===3&&tr().filter(row=>row.classList.contains("pr-chosen")).length===2,"缺失合格对");
      check(tr()[0].textContent.includes("测高条件弱"),"弱角排序");
      change(tr()[1].querySelector("select"),"excluded");
      check(el("apply").disabled&&el("feedback").textContent.includes("上次复核结果"),"旧估算仍可应用或未标明来源");
      await run();
      check(el("feedback").textContent.includes("复用 3 景")&&tr().some(row=>row.textContent.includes("已排除")),"排除后缓存");
      change(tr().find(r=>r.classList.contains("pr-chosen")).querySelector("select"),"locked");
      await run();
      check(el("apply").textContent.includes("1 对"),"锁定未生效");
      el("clear").click();await run();el("apply").click();
      await until(()=>!$("pair-review").open,"结果不能带入");
      check(prod("pair-totals").textContent.includes("主像对 2")&&!prod("pair-evidence").hidden,"分组不一致");
      check(prod("res").value==="10"&&prod("start").disabled,"未应用格距或自动运行");
      prod("plan").click();
      await until(()=>!prod("plan").disabled,"方案检查无响应");
      check(prod("start").disabled&&document.activeElement===prod("cal")&&prod("hint").textContent.includes("M046"),"定标确认未定位实际影像");
      check(prod("pair-batch").contains(prod("cal")),"确认项未显示在像对旁");
      prod("cal").click();prod("plan").click();
      await until(()=>!prod("plan").disabled,"确认定标后方案检查无响应");
      check(!prod("start").disabled&&prod("plan-body").textContent.includes("平差后复核"),"方案缺少复核");
      prod("pair-evidence").scrollIntoView({block:"center"});await snap("review-plan");
      prod("pair-batch").querySelector('.pp-row button[aria-label^="交换"]').click();
      check(prod("pair-evidence").hidden&&prod("start").disabled,"手动修改后仍绑定旧证据");
      prod("pair-review").click();el("history").click();
      await until(()=>$("pr-recall")&&!$("pr-recall").disabled,"没有保存复核条件");
      $("pr-recall").click();check(el("apply").disabled&&el("step").value==="16","未重新复核就能应用");
      el("close").click();
    }else{
      check(el("apply").disabled,"空推荐允许带入");
      if(f.ids.length===35){
        check(el("count").textContent.includes("309")&&tr().length===30,"全量候选没有先于分页");
        el("next").click();check(el("count").textContent.includes("2 /"),"无法翻页");
      }
      el("close").click();
    }
    state.ok=true;
  }catch(e){state.error=e.message+" "+e.stack;}
  finally{state.done=true;}
})();void 0;
