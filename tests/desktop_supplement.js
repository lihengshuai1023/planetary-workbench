(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const c=k=>$("cn-"+k),wait=ms=>new Promise(r=>setTimeout(r,ms));
  const panel=()=>document.querySelector(".cn-supplement");
  function check(value,step){if(!value)throw Error(step+" / "+c("message").textContent+" / "+c("report-body").textContent.slice(0,350));}
  async function until(fn,step){
    for(let i=0;i<600;i++){if(fn())return;await wait(100);}
    check(false,step);
  }
  try{
    await openTask(f.task);
    window.controlUI.showVersion({run_id:f.run,version:f.version});
    await until(()=>!c("review").hidden&&c("summary").querySelector("button"),"读取原版控制网");
    c("summary").querySelector("button").click();
    await until(()=>c("report").open&&c("supplement-open"),"质量详情");
    const route=!f.dense&&(f.names||f.ids)?.length===3;
    if(route){
      c("connectivity").click();
      await until(()=>$("cng-list").querySelector(".cng-route"),"连接图绕行入口");
      $("cng-list").querySelector(".cng-route").click();
    }else c("supplement-open").click();
    await until(()=>c("supplement-check"),"生成建议");
    const more=()=>panel().querySelector('input[type="checkbox"]'),start=c("supplement-start");
    if(route){
      const msg=c("supplement-route");
      check(msg.textContent.includes("候选 1 对")&&!more().checked&&start.disabled,"定向补试不应自动勾选");
      more().click();
      state.route=msg.textContent;
      check(state.route.includes("2 组变为 1 组")&&start.disabled,"未按指定风险预判绕行");
    }
    if(f.dense){
      const dense=c("supplement-dense"),checkBtn=c("supplement-check");
      check(dense&&start.disabled,"未提供加密候选");
      [...panel().querySelectorAll("button")].find(x=>x.textContent==="取消全选").click();
      dense.click();
      check(panel().textContent.includes("优先加密")&&panel().textContent.includes("新增 0")&&more().checked,"未独立加密");
      checkBtn.click();
      await until(()=>!start.disabled,"加密预览");
      check(panel().textContent.includes("拟合区加密")&&panel().textContent.includes("采用间距仍为")&&panel().textContent.includes("逐一核验并复用"),"加密确认项不完整");
      check(c("report").scrollWidth<=c("report").clientWidth+1,"加密面板横向溢出");
      checkBtn.scrollIntoView({block:"center"});
      if(f.snapshots){state.capture="densify";await until(()=>!state.capture,"截图");}
      more().click();
      check(start.disabled,"加密目标变后须重新预览");
      c("report-close").click();
      state.ok=true;
      return;
    }
    check(start.disabled&&more().checked&&panel().textContent.includes("跨源"),"缺少跨源候选或未预览即可运行");
    const rec=()=>[...panel().querySelectorAll("button")].find(x=>x.textContent==="使用推荐").click();
    const choices=c("supplement-batches");
    if(f.names?.length===35){
      check(!choices.hidden&&choices.options.length>1,"大网缺少多轮备选");
      const total=i=>Number(choices.options[i].textContent.match(/(\d+) 对/)[1]);
      const last=choices.options.length-1;
      check(total(last)>total(0),"备选未增加可复核像对");
      choices.selectedIndex=last;
      check(panel().textContent.includes("已勾选 "+total(0)+" /"),"仅查看备选改动了勾选");
      rec();
      check(panel().textContent.includes("已勾选 "+total(last)+" /"),"备选未加入");
    }else check(choices.hidden,"没有备选的三景试验不应显示冗余选择");
    c("supplement-check").click();
    await until(()=>!start.disabled,"补试预览");
    check((f.names?.length===35||panel().textContent.includes("2 → 0"))&&panel().textContent.includes("逐一核验并复用"),"缺少绕行或复用提示");
    check(c("report").scrollWidth<=c("report").clientWidth+1,"对话框横向裁切");
    if(route){
      c("connectivity").click();
      await until(()=>$("cng-nodes").querySelector(".cng-cut"),"中转景入口");
      $("cng-nodes").querySelector(".cng-cut").click();
      $("cng-focus").querySelector(".cng-route").click();
      check(c("supplement-route").textContent.includes("绕过中转景")&&more().checked&&start.disabled,"切换范围应保留选择并使预览失效");
    }
    if(f.snapshots){state.capture="supplement";await until(()=>!state.capture,"截图");}
    if(f.names?.length===35){
      [...panel().querySelectorAll("button")].find(x=>x.textContent==="取消全选").click();
      choices.selectedIndex=0;
    }else more().click();
    check(!more().checked&&start.disabled&&c("supplement-check").disabled,"零勾选");
    rec();
    check(more().checked&&start.disabled&&!c("supplement-check").disabled,"重选没有使预览失效");
    c("report-close").click();
    state.ok=true;
  }catch(e){state.error=e.message+" / "+e.stack;}
  finally{state.done=true;}
})();void 0;
