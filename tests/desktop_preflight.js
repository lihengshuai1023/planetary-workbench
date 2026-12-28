(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const pr=k=>$("pr-"+k),cn=k=>$("cn-"+k);
  const check=(ok,label)=>{if(!ok)throw Error([label,pr("feedback").textContent,pr("message").textContent,
    $("local-camera-hint").textContent,cn("message").textContent].join(" | "));};
  const until=async(fn,label,n=240)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(300);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  try{
    await openTask(f.task);
    window.workbenchView.show("input-panel");
    await until(()=>!$("local-camera").disabled&&$("workspace").dataset.view==="input-panel","没有本地入口");
    await snap("initial-local");
    $("local-camera").click();
    await until(()=>$("pair-review").open,"选片未打开");
    check(!pr("confirm-box").hidden&&!pr("confirm").checked,"ShadowCam 需确认定标");
    pr("run").click();
    check(!pr("run").disabled&&!pr("confirm").checkValidity(),"定标确认失效");
    pr("confirm").click();
    pr("step").value="16";
    const source=pr("surface");
    source.value="height";source.dispatchEvent(new Event("change",{bubbles:true}));
    check(!pr("height_m").disabled&&pr("visibility_m").disabled,"等高面不能编辑");
    source.value="camera";source.dispatchEvent(new Event("change",{bubbles:true}));
    check(pr("height_m").disabled&&!pr("visibility_m").disabled,"不能编辑通视距离");
    pr("visibility_m").value="200";
    pr("spacing").value="10";
    await snap("initial-form");
    pr("run").click();
    await until(()=>!pr("run").disabled,"取样超时",4000);
    if(f.coarse){
      const revise=pr("feedback").querySelector(".pr-sight");
      check(revise&&revise.textContent.includes("改为"),"通视修复按钮缺失");
      await snap("initial-distance");
      revise.click();
      check(Number(pr("visibility_m").value)>200&&document.activeElement===pr("visibility_m"),"未按地形格距修复");
      pr("run").click();
      await until(()=>!pr("run").disabled,"更改通视距离后预检超时",4000);
    }
    check(!pr("feedback").classList.contains("error"),"预检失败");
    check(!pr("apply").disabled&&pr("apply").textContent.includes("控制网"),"没有推荐");
    check(!pr("data").hidden&&pr("results").scrollWidth<=pr("results").clientWidth+2,"结果溢出");
    check(pr("stats").textContent.includes("预计覆盖")&&pr("feedback").textContent.includes("覆盖"),"像对数量与面积覆盖应分开");
    check(pr("feedback").textContent.includes("%")&&pr("message").textContent.includes("保留全部影像"),"目标和带入范围缺失");
    s.preflight={headline:pr("feedback").textContent,area:pr("stats").querySelector("strong").textContent,
      next:pr("message").textContent,goal:pr("coverage").value};
    await snap("initial-results");
    const unchanged=pr("pairs").textContent,head=pr("pairs").tHead;
    check(pr("pairs").querySelector(".pr-link"),"无像对记录");
    if(!Number(pr("rmse").value)&&!pr("position_sigma").value&&!pr("pixel_sigma").value)
      check(!head.textContent.includes("σ"),"未估算时不显示空的高程误差列");
    pr("jump").click();await wait(180);
    const selected=Array.from(pr("pairs").tBodies[0].rows);
    check(pr("filter").value==="chosen"&&document.activeElement===pr("filter")&&selected.length&&
      selected.every(row=>row.classList.contains("pr-chosen")),"推荐清单没有按条件定位");
    const list=pr("pairs").getBoundingClientRect(),panel=pr("results").getBoundingClientRect();
    check(list.top>panel.top-4&&list.top<panel.bottom-25,"推荐列表仍在屏外");
    await snap("initial-recommended");
    const counts=Array.from(pr("details").querySelectorAll("summary")).find(e=>e.textContent.includes("重复覆盖"));
    check(counts&&counts.textContent.includes("至少 2 对")&&!counts.textContent.includes("待核验"),"未核算重复覆盖");
    counts.click();counts.scrollIntoView({block:"start"});await wait(200);
    s.redundancy=counts.parentNode.textContent;
    check(s.redundancy.includes("不共用观测"),"重复覆盖缺少共景提示");
    await snap("initial-shared");counts.click();
    pr("data").scrollIntoView({block:"start"});
    pr("filter").value="all";pr("filter").dispatchEvent(new Event("change"));
    const linksBefore=pr("pairs").textContent;
    check(unchanged===linksBefore,"查看推荐后无法恢复全部像对");
    pr("pairs").querySelector("tbody .pr-link").click();
    await until(()=>!pr("overview").hidden,"单对地图没有打开");
    check(pr("scene").value&&pr("preview").textContent.includes("有值"),"没有区内原图取样");
    check(document.activeElement===pr("overview"),"选中像对后，键盘焦点应能直接返回组合");
    const first=pr("scene").value;
    pr("swap").click();
    check(pr("scene").value!==first&&pr("intensity").value==="100","未能切换左右景");
    await snap("initial-image");
    pr("density").value="medium";pr("density").dispatchEvent(new Event("change"));
    check(!pr("sample").hidden,"没有加密原图的入口");
    pr("sample").click();
    await until(()=>!pr("run").disabled,"加密预览超时",1500);
    check(pr("preview").textContent.includes("有值")&&pr("preview").textContent.includes("不改变统计"),"预览失败 "+pr("preview").textContent);
    check(!pr("apply").disabled&&linksBefore===pr("pairs").textContent,"预览改变推荐");
    check(pr("results").scrollWidth<=pr("results").clientWidth+2,"预览溢出");
    await snap("initial-dense");
    pr("swap").click();pr("swap").click();
    check(pr("sample").hidden&&pr("preview").textContent.includes("有值"),"未复用已加载的加密图");
    pr("overview").click();
    check(pr("scene").value===""&&pr("blend").hidden,"组合地图仍覆盖旧像对");
    pr("apply").click();
    await until(()=>$("workspace").dataset.view==="control-panel"&&cn("direct").value,"优先匹配未带入");
    const links=cn("direct").value;
    check(cn("mode").value==="auto"&&cn("chosen").children.length===f.ids.length,"遗漏相机或仅保留已选对");
    check(cn("message").textContent.includes("优先")&&!cn("links").open,"带入已有推荐时不应强制填写手动连接");
    check(cn("strategy-state").textContent.includes(String(links.split(/[,，]/).length)),"优先像对数不可见");
    s.transfer={message:cn("message").textContent,priority:links,selection:cn("strategy-state").textContent};
    check(!cn("strategy").open&&!cn("build-note").textContent.includes("重新预览"),"首次带入无需展开高级连接或重新预览");
    await snap("initial-control");
    cn("strategy").querySelector("summary").click();
    cn("preflight").scrollIntoView({block:"center"});
    await wait(160);
    cn("preflight").click();
    await until(()=>$("pair-review").open,"控制网预检未打开");
    pr("history").click();
    await until(()=>$("pr-recall")&&!$("pr-recall").disabled,"历史复核不能重开");
    $("pr-recall").click();
    check(!pr("confirm").checked&&pr("step").value==="16"&&pr("apply").disabled,"重复使用旧确认或过期记录");
    pr("confirm").click();
    pr("run").click();
    await until(()=>!pr("run").disabled,"重算超时",3400);
    check(pr("feedback").textContent.includes("复用 "+f.ids.length+" 景"),"缓存未复用");
    pr("apply").click();
    await until(()=>!$("pair-review").open,"选片未保存");
    check(cn("direct").value===links,"优先对被重复添加或丢失");
    check(!cn("links").open,"重复带入无需展开手动填写");
    await snap("initial-repeat");
    if(f.ids.length===3){
      s.modes=[];
      for(const [mode,label] of [["bypass","优先匹配"],["overlap","优先匹配"],["all","全部组合"],["manual","指定像对"]]){
        const auto=mode==="bypass"||mode==="overlap";
        cn("mode").value=mode;
        cn("mode").dispatchEvent(new Event("input",{bubbles:true}));
        cn("mode").dispatchEvent(new Event("change",{bubbles:true}));
        cn("preflight").scrollIntoView({block:"center"});await wait(100);
        cn("preflight").click();
        await until(()=>$("pair-review").open,"未打开复核 "+mode);
        check(!$("pr-recall"),"新会话中仍挂着旧的条件恢复按钮");
        pr("history").click();
        await until(()=>!pr("history-box").hidden&&$("pr-recall")&&!$("pr-recall").disabled,"未读取已保存复核");
        $("pr-recall").click();
        check(!pr("confirm").checked&&pr("step").value==="16","重复使用确认或误读上一次复核条件");
        pr("confirm").click();pr("run").click();
        await until(()=>!pr("run").disabled,"模式复核超时",3400);
        check(pr("feedback").textContent===s.preflight.headline.replace("复用 0 景","复用 3 景"),"恢复的推荐与原条件不同");
        check(!pr("apply").disabled&&pr("apply").textContent.includes(label)&&
          pr("message").textContent.includes("优先匹配")===auto,"连接方式发生误导 "+mode);
        const button=pr("apply").textContent;
        await snap("mode-"+mode);pr("apply").click();
        await until(()=>!$("pair-review").open&&!cn("preflight").disabled,"未返回控制网 "+mode);
        check(cn("mode").value===mode&&cn("direct").value===links,"复核不应改变模式或重复带入 "+mode);
        check(cn("links").hidden===(mode==="all")&&cn("links").open===(mode==="manual"),"手动输入状态与模式不符 "+mode);
        check(cn("neighbors").disabled===!auto,"邻景数状态与模式不符 "+mode);
        if(auto)check(cn("message").textContent.includes(mode==="bypass"?"绕行":"已知共区"),"未说明补充条件 "+mode);
        s.modes.push({mode,button,hint:cn("message").textContent});
      }
    }
    s.ok=true;
  }catch(e){s.error=e.message+" "+e.stack;}
  finally{s.done=true;}
})();void 0;
