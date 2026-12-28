(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms)),d=k=>$("dt-"+k);
  const check=(ok,label)=>{if(!ok)throw Error([label,d("message").textContent,$("rv-message").textContent].join(" | "));};
  const until=async(fn,label,n=250)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(400);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  function select(key,value){
    d(key).value=value;
    check(d(key).value===value,"选项缺失 "+key);
    d(key).dispatchEvent(new Event("change",{bubbles:true}));
  }
  try{
    await openTask(f.task);
    await window.productionUI.showRun(f["review-ortho"]);
    await until(()=>$("df-open"),"正射运行未加载");
    $("df-open").click();
    await until(()=>d("dialog").open,"没有 DOM 设置");
    check(!d("transition").checked&&d("transition").parentElement.hidden,"试验功能默认开启");
    select("blend","adaptive");
    check(!d("transition").disabled,"双源选景未启用");
    d("none").click();d("fields").querySelector(".dt-list input").click();
    check(d("transition").disabled&&$("df-transition-note").textContent.includes("同时勾选"),"单源设置");
    d("all").click();d("transition").click();
    check(!d("tone-method").disabled&&d("tone-method").value==="classic","明暗带需单独选择");
    select("tone-method","halo_guard");
    d("transition").click();
    check(d("tone-method").disabled&&d("tone-method").parentElement.hidden,"关闭过渡时明暗带仍参与");
    d("transition").click();
    d("transition").scrollIntoView({block:"center"});
    check(d("transition").checked&&d("dialog").scrollWidth<=d("dialog").clientWidth+2,"窄窗口截断");
    await snap("transition-settings");
    d("check").click();
    await until(()=>!d("start").disabled||d("message").classList.contains("error"),"检查等待超时");
    check(!d("start").disabled&&d("checks").textContent.includes("跨源过渡"),"检查说明");
    check(d("checks").textContent.includes("亮暗反转"),"未启用逐景光照时提示不符");
    select("blend","multiscale");check(d("start").disabled&&d("transition").parentElement.hidden,"改动未作废");
    d("close").click();
    await window.productionUI.showRun(f["transition-1"]);
    await until(()=>$("df-compare"),"过渡报告");
    const container=$("df-compare").closest("details");
    if(container)container.open=true;
    $("df-compare").scrollIntoView({block:"center"});
    check($("df-transition-result").textContent.includes("8,351"),"固定接缝边数");
    await snap("transition-report");
    $("df-compare").click();
    await until(()=>$("rv-dialog").open&&$("rv-run-b").value===f["transition-1"]&&
        $("rv-layer-b").value==="display/product"&&$("rv-change-info").textContent.includes("共同"),"过渡前后卷帘");
    check($("rv-layers").querySelector('[data-layer="display/unadjusted"][aria-current="true"]'),"卷帘左图");
    check($("rv-method").value==="swipe","自动选择卷帘");
    await snap("transition-map");
    $("rv-close").click();await wait(160);
    for(const [key,role] of [["shift","tone_shift"],["guard","tone_guard"]]){
      $("df-"+key).click();
      await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector(`[data-layer="display/${role}"][aria-current="true"]`),"改变量与保护图");
      await snap("transition-"+key);
      $("rv-close").click();await wait(120);
    }
    $("df-open").click();
    await until(()=>d("dialog").open,"另存方案");
    check(d("transition").checked&&!d("transition").disabled,"未保留过渡设置");
    d("transition").click();d("check").click();
    await until(()=>!d("start").disabled||d("message").classList.contains("error"),"取消过渡重检");
    check(!d("start").disabled&&!d("checks").textContent.includes("跨源过渡"),"未切回原版");
    d("close").click();
    await window.productionUI.showRun(f["height-pair-transition"]);
    await until(()=>$("df-check-map"),"缺少相邻景检查");
    check($("df-pair-review").textContent.includes("3,893"),"复核格数");
    $("df-check-map").scrollIntoView({block:"center"});
    await snap("seampair-summary");
    $("df-check-map").click();
    await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="display/seam_code"][aria-current="true"]'),"两景复核地图");
    await snap("seampair-map");
    $("rv-close").click();await wait(100);
    $("df-open").click();
    await until(()=>d("dialog").open,"检查参数版");
    check(d("seam-pairs").checked&&d("transition").checked&&!d("seam-pairs").disabled,"未保留接缝两景复核");
    d("transition").click();
    d("check").click();
    await until(()=>!d("start").disabled||d("message").classList.contains("error"),"复查等待超时");
    check(!d("start").disabled&&d("checks").textContent.includes("相邻景"),"复核查验");
    d("close").click();
    if(f.profile){
      await window.productionUI.showRun(f.profile);
      await until(()=>$("df-halo-summary"),"明暗带报告");
      const panel=$("df-halo-summary"),section=panel.closest("details");
      if(section)section.open=true;
      check(panel.textContent.includes("255 → 2")&&panel.textContent.includes("282 → 4"),"同位置明暗带核验");
      panel.scrollIntoView({block:"center"});
      await snap("halo-summary");
      for(const [key,role] of [["initial","tone_initial"],["halo-map","tone_review"]]){
        $("df-"+key).click();
        await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="display/'+role+'"][aria-current="true"]'),"明暗带证据地图");
        await snap("halo-"+key);
        $("rv-close").click();await wait(150);
      }
      $("df-open").click();
      await until(()=>d("dialog").open,"载入明暗带选项");
      check(d("tone-method").value==="halo_guard"&&!d("tone-method").disabled&&$("df-halo-note").textContent.includes("同一景内"),"光照选项重载");
      select("tone-method","classic");
      d("check").click();
      await until(()=>!d("start").disabled||d("message").classList.contains("error"),"关闭保护后复核");
      check(!d("start").disabled&&!d("checks").textContent.includes("明暗带"),"恢复初版选项");
      d("close").click();
    }
    if(f.guided){
      await window.productionUI.showRun(f.guided);
      await until(()=>$("df-halo-summary")?.textContent.includes("接缝引导"),"缺少接缝引导复核");
      const section=$("df-halo-summary").closest("details");
      if(section)section.open=true;
      check(!$("df-initial")&&$("df-halo-summary").textContent.includes("原有峰谷增强"),"独立过渡结果");
      $("df-halo-summary").scrollIntoView({block:"center"});
      await snap("guided-summary");
      $("df-halo-map").click();
      await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="display/tone_review"][aria-current="true"]'),"引导复核图");
      await until(()=>$("rv-map").getAttribute("aria-busy")==="false"&&$("rv-flag-filter").value==="1024"&&$("rv-flag-overlay").checked,"没有筛出原峰谷增强位置");
      await snap("guided-qa");
      const seek=async name=>{
        const b=$("rv-flag-"+name);
        b.click();
        await until(()=>!b.disabled,"复查标记查找没有结束");
        const found=$("rv-flag-found").textContent;
        check(found.includes("列"),"没有定位到对应标记 "+found);
        check($("rv-readout").textContent.includes("原有峰谷增强"),"当前位置未显示真实复查标记");
        return found;
      };
      const first=await seek("next");
      check((await seek("next"))!==first,"下一处没有前进");
      check((await seek("prev"))===first,"上一处没有返回");
      await snap("guided-spot");
      $("rv-flag-filter").value="1";$("rv-flag-filter").dispatchEvent(new Event("change"));
      await until(()=>$("rv-flag-found").textContent.includes("定位首个"),"切换标记未重置");
      $("rv-flag-overlay").click();
      await until(()=>+$("rv-map").dataset.loaded>0,"关闭判读图后未重绘标记");
      await snap("guided-seeds");
      $("rv-close").click();await wait(180);
      $("df-open").click();
      await until(()=>d("dialog").open,"恢复接缝引导参数");
      check(d("tone-method").value==="seam_tone"&&!d("tone-method").disabled&&$("df-halo-note").textContent.includes("光照类别"),"接缝引导恢复");
      d("tone-method").scrollIntoView({block:"center"});
      await snap("guided-settings");
      d("check").click();
      await until(()=>!d("start").disabled||d("message").classList.contains("error"),"检查接缝引导设置");
      check(!d("start").disabled&&d("checks").textContent.includes("±3.2"),"接缝引导参数预检");
      select("tone-method","protect_peaks");
      check(d("start").disabled&&$("df-halo-note").textContent.includes("原有峰谷"),"峰谷保护未重置确认");
      d("check").click();
      await until(()=>!d("start").disabled||d("message").classList.contains("error"),"检查峰谷保护设置");
      check(!d("start").disabled&&d("checks").textContent.includes("原有峰谷"),"接缝引导的峰谷保护未生效");
      select("tone-method","classic");
      check(d("start").disabled,"改选方法后没有清理旧确认");
      d("close").click();
    }
    if(f.sourceReview){
      await window.productionUI.showRun(f.sourceReview);
      await until(()=>$("df-source-review"),"主景视图未载入");
      const panel=$("df-source-review"),section=panel.closest("details");
      if(section)section.open=true;
      panel.scrollIntoView({block:"center"});
      await snap("review-summary");
      $("df-source-map").click();
      await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="display/source_review"][aria-current="true"]'),"主景复核图层");
      const filter=$("rv-flag-filter");
      await until(()=>$("rv-map").getAttribute("aria-busy")==="false"&&[...filter.options].some(o=>o.value==="8"&&!o.disabled),"缺少异源备选");
      filter.value="8";filter.dispatchEvent(new Event("change"));
      $("rv-flag-next").click();
      await until(()=>!$("rv-flag-next").disabled&&$("rv-flag-found").textContent.includes("列"),"查找备选对应像元");
      const point=$("rv-readout").textContent;
      check(point.includes("异源备选")&&point.includes("主景邻域信号比")&&point.includes("异源备选影像"),"缺少信号或判读依据 "+point);
      await snap("review-point");
      check($("rv-source-compare")&&$("rv-source-compare").getBoundingClientRect().bottom<=$("rv-right").getBoundingClientRect().bottom,"对照操作未直接显示");
      $("rv-source-compare").click();
      const shown=()=>$("rv-sources")?.getAttribute("aria-busy")==="false";
      await until(shown,"未读到两景的原始正射");
      const viewer=$("rv-sources");
      check(viewer.querySelectorAll("canvas").length===2&&viewer.textContent.includes("I/F")&&viewer.textContent.includes("辐亮度"),"同位置主备选及物理单位 "+viewer.textContent);
      const [extent,arrange]=viewer.querySelectorAll("select");
      await snap("review-sources");
      arrange.value="swipe";arrange.dispatchEvent(new Event("change"));
      check(viewer.querySelectorAll("canvas").length===1&&!viewer.querySelector("input[type=range]").hidden,"缺少原图卷帘");
      extent.value="32";extent.dispatchEvent(new Event("change"));
      extent.value="128";extent.dispatchEvent(new Event("change"));
      await until(()=>shown()&&viewer.querySelector("canvas")?.width===257,"切换原分辨率查看范围");
      const slider=viewer.querySelector("input[type=range]");
      slider.value="38";slider.dispatchEvent(new Event("input"));
      await snap("review-swipe");
      viewer.querySelector("button").click();
      check(!$("rv-sources")&&$("rv-dialog").open&&$("rv-readout").textContent===point,"返回后丢失标记位置");
      $("rv-source-compare").click();
      await until(shown,"重新对照两景");
      const detail=$("rv-sources");
      const tags=[...detail.querySelectorAll("strong")].map(el=>el.textContent.split(" · ").at(-1));
      const lock=$("rv-source-lock"),exclude=$("rv-source-exclude");
      check(lock?.disabled&&exclude?.disabled&&!$("rv-source-tools").hidden,"未框选不得锁定");
      const paint=canvas=>{
        const b=canvas.getBoundingClientRect();
        for(const [kind,t] of [["pointerdown",.534],["pointermove",.47],["pointerup",.47]]){
          canvas.dispatchEvent(new PointerEvent(kind,{pointerId:7,pointerType:"mouse",button:0,isPrimary:true,
            clientX:b.left+b.width*t,clientY:b.top+b.height*t,bubbles:true}));
        }
      };
      paint(detail.querySelectorAll("canvas")[1]);
      check(!lock.disabled&&!exclude.disabled&&$("rv-source-range").innerText.includes("原正射有值"),"并排图框选未生效 "+$("rv-source-range").innerText);
      await snap("review-frame");
      const [range,swipe]=detail.querySelectorAll("select");
      swipe.value="swipe";swipe.dispatchEvent(new Event("change"));
      check(!lock.disabled,"切换卷帘丢失框选");
      range.value="32";range.dispatchEvent(new Event("change"));
      await until(shown,"从正射重新取样");
      check(lock.disabled&&exclude.disabled,"换窗口后沿用了旧范围");
      paint(detail.querySelector("canvas"));
      await snap("review-frame-swipe");
      lock.click();
      await until(()=>$("rv-fix-plan"),"未带入返工 "+$("rv-source-range")?.textContent);
      check(!$("rv-sources")&&$("rv-fix-mode").value==="lock"&&$("rv-fix-source").selectedOptions[0].innerText.includes(tags[1]),"锁定备选错误");
      check($("rv-fix-evidence")?.textContent.includes("均有备选原值"),"锁定前未核实备选覆盖");
      check($("rv-fix-start").disabled,"预演前不得启动");
      $("rv-fix-plan").click();
      await until(()=>!$("rv-fix-plan").disabled,"未完成返工检查",600);
      check(!$("rv-fix-start").disabled,"局部返工不可执行 "+$("rv-readout").innerText.slice(-180));
      await snap("review-repair-plan");
      $("rv-fix-mode").value="exclude";$("rv-fix-mode").dispatchEvent(new Event("change",{bubbles:true}));
      check($("rv-fix-start").disabled,"编辑后没有清空确认状态");
      check($("rv-fix-evidence").textContent.includes("待核实"),"改变处理方式后误用了备选覆盖");
      $("rv-fix-cancel").click();
      await until(()=>$("rv-source-compare"),"取消后未回到查值点");
      check($("rv-readout").textContent===point,"取消后没有恢复查值点");
      $("rv-source-compare").click();
      await until(shown,"重开排除主景");
      const bar=$("rv-source-tools");
      bar.querySelector("button").click();
      check(!$("rv-source-exclude").disabled,"整窗不可用");
      $("rv-source-exclude").click();
      await until(()=>$("rv-fix-plan"),"未带入排除主景");
      check($("rv-fix-mode").value==="exclude"&&$("rv-fix-source").selectedOptions[0].innerText.includes(tags[0]),"排除影像错误");
      $("rv-fix-cancel").click();
      await until(()=>$("rv-source-compare"),"排除取消后未回到查值点");


      $("rv-close").click();await wait(180);
      for(const [button,role] of [["other","alternative_source"],["signal","source_signal"]]){
        $("df-source-"+button).click();
        await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer="display/'+role+'"][aria-current="true"]')&&$("rv-map").getAttribute("aria-busy")==="false"&&+$("rv-map").dataset.loaded>0,"复核图 "+role);
        $("rv-close").click();await wait(180);
      }
      $("df-open").click();
      await until(()=>d("dialog").open,"未能重开质量复核设置");
      check(d("source-review").checked,"没有沿用主景复核选择");
      d("source-review").scrollIntoView({block:"center"});
      await snap("review-settings");
      d("check").click();
      await until(()=>!d("start").disabled||d("message").classList.contains("error"),"复核设置预检");
      check(!d("start").disabled&&d("checks").textContent.includes("异源备选"),"方案缺少复核图说明");
      d("source-review").click();check(d("start").disabled,"复核层改变后旧确认仍有效");
      d("close").click();
    }
    s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();void 0;
