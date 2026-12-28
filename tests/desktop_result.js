(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const r=k=>$("rv-"+k),sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(ok,msg){if(!ok)throw Error(msg+" · "+r("message").textContent+" · "+r("change-info").textContent);}
  async function until(fn,msg,n=200){
    for(let i=0;i<n;i++){if(fn())return;await sleep(90);}
    check(false,msg);
  }
  const change=(key,v)=>{r(key).value=v;r(key).dispatchEvent(new Event("change",{bubbles:true}));};
  async function capture(name){
    await sleep(370);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截图失败");}
  }
  const loaded=()=>Number(r("map").dataset.loaded)>0;
  function tap(x,y){
    const target=r("map").querySelector(".ol-viewport");
    const box=target.getBoundingClientRect();
    const options={pointerId:12,isPrimary:true,button:0,clientX:box.left+box.width*x,clientY:box.top+box.height*y,pointerType:"mouse",bubbles:true};
    for(const kind of ["pointerdown","pointerup"])target.dispatchEvent(new PointerEvent(kind,options));
  }
  try{
    if(f.software){
      const get=HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext=function(kind,...args){
        return kind==="webgl2"?null:get.call(this,kind,...args);
      };
    }
    await openTask(f.task);
    await window.productionUI.showRun(f.run);
    if(f.previous){
      const d=k=>$("dt-"+k);
      check(d("refresh"),"没有下游更新入口");
      d("refresh").click();await until(()=>d("dialog").open,"更新面板");
      const set=(k,v)=>{d(k).value=v;d(k).dispatchEvent(new Event("change",{bubbles:true}));};
      set("prior",f.previous);check(d("prior").value===f.previous,"没有对应父版本");
      async function inspect(){
        d("check").click();
        await until(()=>!d("start").disabled||d("message").classList.contains("error"),"预检结果");
        check(!d("start").disabled,d("message").textContent);
        check(d("checks").querySelector(".dt-impact svg"),"未标出影响范围");
        const impact=d("checks").querySelector(".dt-impact");
        if(impact.innerText.includes("整幅更新"))check(impact.querySelector(".dt-reason")?.innerText,"看不到整幅更新的原因");
        check(d("checks").querySelector("details p"),"缺少完整核验说明");
        return d("checks").innerText.slice(0,185);
      }
      state.impact=await inspect();await capture("planned");
      set("policy","whole");check(d("start").disabled&&!d("checks").textContent,"旧结果必须清空");
      state.whole=await inspect();
      check(state.whole.includes("整幅更新"),"整幅选项");
      d("close").click();check(!d("dialog").open,"关闭下游预检");state.ok=state.done=true;return;
    }
    if(f.spots){
      const entry=document.querySelector(".rv-spot-revisions");
      check(entry,"同点对照入口");
      entry.querySelector("select").value=f.spots;
      entry.querySelector("select").dispatchEvent(new Event("change",{bubbles:true}));
      check(entry.querySelector("select").value===f.spots,"找不到同点对照版 B");
      entry.querySelector("button").click();
      await until(()=>r("dialog").open&&r("paired-spots")&&loaded(),"逐光斑对照");
      check(r("change-info").textContent.includes(f.spots.slice(0,8)),"缺 B 版本号");
      const paired=r("paired-spots").textContent;
      check(paired.includes(f.comparisonOnly?"仅作高程对照":"调参组")&&paired.includes("轨"),"记录用途或同点计数不符");
      if(f.comparisonOnly)check(!paired.includes("调参组")&&paired.includes("不参与平差"),"对照点集误作调参组");
      check(r("right").scrollWidth<=r("right").clientWidth+1,"高差对照侧栏溢出");
      await capture("spots-compare");
      for(const k of ["worst","best"]){
        r("paired-spots").querySelector('[data-spot="'+k+'"]').click();
        await until(()=>r("readout").querySelector(".rv-spot-point")&&loaded(),"光斑定位");
        check(r("method").value==="spots"&&Number(r("map").dataset.spots)>0,"无光斑变化标记");
        check(r("readout").textContent.includes(k==="worst"?"增加":"减小"),"高差方向有误");
        check(r("readout").textContent.includes("A 版原值与来源"),"B 版地图下须标清原值的版本");
        state[k]=r("readout").textContent.slice(0,116);
        if(k==="worst")await capture("spot-worst");
        r("fit").click();await until(loaded,"光斑分布");
        if(k==="best")await capture("spots-dots");
      }
      change("method","difference");await until(loaded,"格内平均高差");
      r("versus").click();r("close").click();state.ok=state.done=true;return;
    }
    const trigger=document.querySelector(`button[data-view="${f.step}"]`);
    check(trigger,"缺少查看成果入口");trigger.click();
    await until(()=>r("dialog").open&&loaded(),"图层未载入");
    if(f.switchTo){
      // 使用真实图层与交付目录，只延后一次响应并模拟两次临时读取失败。
      const other=await api("tasks/"+f.task+"/production/"+f.switchTo);
      const fetchLive=window.fetch;
      let hold,release,failed,seen=[];
      const pending=new Promise(resolve=>release=resolve);
      window.fetch=async(url,opts)=>{
        if(String(url).endsWith("/view/layers")&&String(url).includes(f.switchTo)&&!hold){
          hold=true;await pending;
        }
        if(String(url).endsWith("/view/delivery_setup"))seen.push(JSON.parse(opts.body).layer);
        if(failed&&String(url).endsWith("/view/"+failed)){
          failed=null;
          return new Response(JSON.stringify({error:"模拟临时读取失败"}),{status:503,headers:{"Content-Type":"application/json"}});
        }
        return fetchLive(url,opts);
      };
      try{
        const former=r("export").onclick;
        const opening=window.resultView.show(other,"removed/product");
        await until(()=>hold,"未请求新运行");
        r("export").click();former();
        check(r("export").disabled&&!seen.length&&!r("export-dialog").open,"目录未返回时导出了原运行");
        release();await opening;
        check(r("message").textContent.includes("指定图层已不可用")&&!loaded()&&r("export").disabled,
          "缺失图层时不应改选第一层");
        await capture("result-layer-missing");
        check(!r("recover").hidden,"缺失图层应有入口");
        r("list").click();r("recover-action").click();
        check(!r("left").hidden&&r("layers").contains(document.activeElement),"未回到可选图层");
        const buttons=[...r("layers").querySelectorAll("button")];
        const main=buttons.find(b=>b.dataset.layer.endsWith("/product"));
        const second=buttons.find(b=>b!==main);
        check(main&&second,"切换复查至少需主成果与另一图层");
        main.click();await until(()=>loaded()&&!r("export").disabled,"手动选回主成果");
        r("line").click();await sleep(220);tap(.36,.47);await sleep(420);tap(.65,.58);
        await until(()=>!r("csv").disabled,"未读取第二版剖面");
        failed="inspect";second.click();
        await until(()=>r("message").textContent.includes("模拟临时读取失败"),"未呈现切层失败");
        check(!loaded()&&r("csv").disabled&&r("profile").hidden&&!r("grid").textContent&&r("export").disabled,
          "切层失败残留旧图或可导出内容");
        await capture("result-switch-failed");
        check(!r("recover").hidden&&r("recover-action").textContent.includes("重试"),"缺少图层重试入口");
        r("recover-action").click();await until(()=>loaded()&&r("recover").hidden,"未恢复选中的图层");
        check(second.getAttribute("aria-current")==="true","重试时意外换层");
        main.click();await until(()=>loaded()&&!r("export").disabled,"重新打开有效图层");
        r("close").click();
        failed="delivery_status";
        await window.resultDelivery.show(other,main.dataset.layer.split("/")[0]);
        check(r("export-dialog").open&&!r("export-recheck").hidden&&r("export-go").disabled,
          "关窗事件误关了独立交付或查询未完成就允许提交");
        r("export-recheck").click();
        await until(()=>!r("export-options").disabled,"重查没有恢复交付窗口");
        check(r("export-about").textContent.includes(f.switchTo.slice(0,8))&&seen.length===1&&seen[0]===main.dataset.layer,
          "重新查询关联了另一版运行或图层");
        await capture("result-delivery-recovered");
        r("export-close").click();state.ok=state.done=true;return;
      }finally{release();window.fetch=fetchLive;}
    }
    if(f.sites){
      r("gaps").click();
      await until(()=>r("issue-rows"),"缺口列表");
      const choices=r("sites");
      check(choices,"没有风险位置列表");
      const select=choices.querySelector("select");
      select.value=f.sites;
      check(select.value===f.sites,choices.textContent);
      choices.open=true;
      await until(()=>choices.querySelector("[data-site]"),"未找到该类位置");
      let site=choices.querySelector("[data-site]");
      state.first=site.textContent;
      check(!state.first.includes("数值未知")&&state.first.includes("行 "),"缺少位置或依据");
      r("site-id").value=f.sites+"-1";r("site-locate").click();
      await until(()=>choices.querySelector('[data-site][aria-current="true"]'),"按报告编号定位");
      site=choices.querySelector('[data-site][aria-current="true"]');
      check(site.textContent===state.first,"报告与定位的编号不一致");
      await until(()=>document.querySelector(".rv-hit")&&r("readout").textContent.includes("零基"),"定位复核区");
      const ij=state.first.match(/行 (\d+) · 列 (\d+)/);
      check(ij&&r("readout").textContent.includes("行 "+ij[1]+" · 列 "+ij[2]),"实际位置与列表不符");
      check(!r("dialog").querySelector(".rv-site[aria-busy]"),"仍在加载");
      await capture("site-"+f.sites);
      if(f.step==="merged"){
        if(f.sites==="cross"){
          const filter=r("issue-panel").querySelector('[data-source="cross"]');
          check(filter?.getAttribute("aria-pressed")==="true"&&r("map-label").textContent.includes("跨传感器高差冲突"),"跨源冲突定位未单独筛选");
          filter.click();check(filter.getAttribute("aria-pressed")==="false","未返回全部冲突");
          filter.click();check(filter.getAttribute("aria-pressed")==="true","未切回跨源冲突");
        }
        const details=r("pair-review");
        check(details,"缺少按像对复核入口");
        details.open=true;
        await until(()=>details.querySelectorAll("button[data-pair]").length>=2||details.querySelector(".error"),"逐对核查");
        check(!details.querySelector(".error"),details.textContent);
        const second=details.querySelectorAll("button[data-pair]")[1];
        state.pair=second.parentNode.textContent;
        const missing=state.pair.includes("该对在本格缺测");
        check(state.pair.includes("纯立体贡献")&&!state.pair.includes("贡献 待核实")&&
          (missing?state.pair.includes("纯立体贡献 0%")&&!state.pair.includes("改正 "):state.pair.includes("改正 ")),"单对证据不完整 "+state.pair);
        second.click();
        check(r("match-pair").value===second.dataset.pair&&r("fix-start").disabled,"未带入指定像对");
        check(r("readout").textContent.includes("复核位置 · 行 "+ij[1]+" 列 "+ij[2])&&
          r("readout").textContent.includes("该对在此格有值")===!missing,"复核位置或对原有量测的提示不符");
        r("fix-cancel").click();
        await until(()=>r("pair-review")&&r("pair-review")!==details,"取消后没有返回点位");
      }
      if(f.sites==="seam"){
        const seam=r("seam-review"),link=seam?.querySelector("[data-seam-step]");
        check(link&&seam.textContent.includes("邻格减本格"),"未显示接缝邻景");
        state.edge=seam.textContent.slice(0,170);
        const delta=Number(state.edge.match(/邻格减本格 ([-\d.]+)/)[1]);
        check(Math.abs(delta)===Number(state.first.match(/格 · ([\d.]+) /)[1]),"邻格与风险列表跳变不一致");
        link.click();
        check(r("fix-source").value===link.dataset.seamStep&&!r("fix-mode").value&&r("fix-plan").disabled,"接缝未带入正确邻景或默认锁定");
        change("fix-mode","exclude");
        check(!r("fix-plan").disabled&&r("fix-start").disabled,"接缝预演与执行未分开");
        r("fix-cancel").click();
        await until(()=>r("seam-review")&&r("seam-review")!==seam,"取消后没有返回接缝");
      }
      site.nextElementSibling.click();
      await until(()=>r("issue-panel").textContent.includes("框选 ·")&&(f.step==="merged"?r("rematch"):r("fix")),"没有按局部风险定位");
      if(f.sites==="seam"){
        check(r("seam-draw"),"没有手绘接缝入口");
        const arm=()=>r("issue-box").getAttribute("aria-pressed")==="true";
        const cancel=()=>!r("dialog").dispatchEvent(new Event("cancel",{cancelable:true}));
        r("issue-box").click();
        check(arm()&&cancel()&&!arm()&&r("dialog").open,"框选未先于成果窗口取消");
        r("issue-box").click();r("line").click();
        check(!arm()&&r("line").getAttribute("aria-pressed")==="true","切换剖面后框选仍在拦截鼠标");
        r("issue-box").click();r("seam-draw").click();
        check(!arm()&&r("seam-finish"),"切换手绘后框选未释放");
        r("jump").click();check(r("message").textContent.includes("取消绘制"),"定位提示未区分手绘");
        check(cancel()&&!r("seam-finish")&&r("dialog").open,"取消手绘不应关闭成果");
        r("seam-draw").click();
        check(r("seam-finish")?.disabled&&r("seam-undo").disabled,"空轮廓不应提交");
        for(const [x,y] of [[.22,.42],[.51,.42],[.22,.66]]){tap(x,y);await sleep(395);}
        check(!r("seam-finish").disabled,"三点未能形成闭合区 "+r("readout").textContent);
        r("seam-undo").click();check(r("seam-finish").disabled,"两点也能提交");
        tap(.22,.65);await sleep(400);
        r("seam-finish").click();
        check(!r("fix-mode").value&&!r("fix-source").value&&r("fix-plan").disabled,"手绘后不应默认锁定");
        state.polygon=r("readout").textContent.slice(0,67);
        const inventory=r("scene-window"),first=r("fix-source").options[1].value;
        inventory.open=true;
        const scenePick=()=>inventory.querySelector("button[data-scene='"+first+"']");
        await until(()=>scenePick(),"未能读取原始正射影像");
        check(inventory.textContent.includes("手绘区")&&r("fix-plan").disabled&&!r("fix-source").value,"逐景复核误改选择");
        const order=inventory.querySelector("select");
        order.value="lock_loss";order.dispatchEvent(new Event("change",{bubbles:true}));
        state.sceneContribution=scenePick().parentNode.textContent.slice(0,126);
        scenePick().click();
        check(r("fix-source").value===first&&scenePick().disabled&&r("fix-plan").disabled,"带入选景后跳过了处理方式选择");
        inventory.open=false;
        change("fix-mode","exclude");
        check(!r("fix-plan").disabled&&r("fix-start").disabled,"手绘缺少预演");
        r("fix-plan").click();
        await until(()=>!r("fix-plan").disabled,"手绘区预演未返回");
        check(!r("fix-start").disabled&&r("readout").textContent.includes("所选景原值覆盖"),"缺少手绘区支撑 "+r("readout").textContent.slice(-240));
        state.preview=r("readout").textContent.match(/区域内 .*?格。/)?.[0];
        state.contribution=r("readout").textContent.match(/原版参与判读图合成 .*?格。/)?.[0];
        check(state.contribution||r("readout").textContent.includes("旧版无可核对"),"未核对原混合贡献");
        check(/所选景原值覆盖 [1-9]/.test(state.preview),"预演未计算实测来源覆盖");
        r("seam-edit").click();
        check(!r("seam-finish").disabled&&r("readout").textContent.includes("已绘 3"),"返修未保留边界");
        r("seam-cancel").click();
      }
      const targeted=r("target-repair");
      check(targeted&&!targeted.hidden&&targeted.dataset.reason===f.sites,"框选缺少定向补选");
      state.directed=targeted.textContent;
      const edit=f.step==="merged"?r("rematch"):r("fix");
      check(edit,"无法预演返工");
      edit.click();
      await until(()=>r("fix-plan"),"没有局部返工表单");
      state.scope=r("readout").textContent.slice(0,125);
      const dims=state.scope.match(/宽 (\d+) × 高 (\d+)/);
      check(dims&&Number(dims[1])<=64&&Number(dims[2])<=64,"错误扩大了局部范围 "+state.scope);
      check(r("fix-start").disabled,"未经预演不得启动");
      if(f.sites==="cross"){
        check(r("fix-mode").value==="cross"&&r("readout").textContent.includes("其他格保留本对原量测"),"重匹配没有限制到冲突掩膜");
      }
      const field=f.step==="merged"?"match-pair":"fix-source";
      check(r("fix-plan").disabled&&!r(field).value,"多个候选时不能默认取第一条");
      if(f.sites==="cross"){
        const panel=r("pair-window"),pick=()=>panel.querySelector("button[data-pick]");
        panel.open=true;
        await until(pick,"没有给出对比数据");
        check(panel.textContent.includes("对比跨源高差冲突")&&r("fix-plan").disabled,"比较时不应自动勾选");
        state.windowEvidence=panel.textContent.slice(0,70);
        if(r("conflict-detail")){
          const example=r("conflict-detail").querySelector("button[data-decision]");
          if(example){
            example.click();
            check(r("conflict-detail").textContent.includes("仍按原框预演")&&!r(field).value&&r("fix-plan").disabled,
                "定位冲突时误改像对或范围");
            state.conflictLocate=r("conflict-detail").textContent.slice(0,144);
            r("conflict-back").click();
          }
        }
        const sort=panel.querySelector("select");
        sort.value="indirect";sort.dispatchEvent(new Event("change",{bubbles:true}));
        const chosen=pick().dataset.pick;
        pick().click();
        check(r(field).value===chosen&&pick().disabled,"对比选择没有带回预演");
        state.windowPair=pick().parentNode.textContent.slice(0,119);
        const currentSensor=r(field).selectedOptions[0].dataset.sensor;
        const other=Array.from(r(field).options).find(o=>o.dataset.sensor&&o.dataset.sensor!==currentSensor);
        if(other){
          panel.open=false;
          change("fix-mode",currentSensor);
          change(field,other.value);
          check(r("fix-mode").value===currentSensor&&r("fix-plan").disabled&&!r(field).validity.valid&&
            r("readout").textContent.includes("请改选"),"传感器冲突时不能静默换成只补缺测");
          change(field,chosen);
          check(!r("fix-plan").disabled&&r(field).validity.valid,"改回同源像对后应可预演");
          state.sensorGuard=true;
          panel.open=true;
        }
        change("fix-mode","holes");
        await until(()=>pick()&&panel.textContent.includes("对比全部"),"未恢复全窗口对比");
        check(!r("conflict-detail"),"切换范围后仍显示跨源冲突统计");
        change("fix-mode","cross");
        check(panel.textContent.includes("对比跨源高差冲突"),"范围缓存串用");
        panel.open=false;
      }else change(field,r(field).options[1].value);
      check(!r("fix-plan").disabled&&r("fix-start").disabled,"指定来源后预演状态有误");
      await capture("site-"+f.sites+"-scope");
      if(f.sites==="cross"){
        r("fix-plan").click();
        await until(()=>!r("fix-plan").disabled,"量测预演未完成");
        const rebuild=r("baseline-preview");
        if(rebuild){
          check(r("fix-start").disabled&&r("readout").textContent.includes("算法已更新"),"旧算法版本能绕过检查");
          rebuild.click();
          await until(()=>!r("fix-plan").disabled,"重建融合对照预演未完成");
          check(r("match-pair").disabled&&r("fix-mode").value==="baseline"&&r("readout").textContent.includes("仅重建全区融合对照"),"错误预演 "+r("readout").textContent.slice(-175));
          state.baseline=true;
        }else check(r("readout").textContent.includes("其中本对原有值"),"缺少实际范围 "+r("readout").textContent.slice(-175));
        check(!r("fix-start").disabled,"方案不满足运行条件 "+r("readout").textContent.slice(-180));
        change("fix-mode","holes");
        check(r("fix-start").disabled,"改动后仍可提交旧预演");
      }
      r("fix-cancel").click();targeted.click();
      await until(()=>!r("dialog").open&&(!$("sm-pending").hidden||$("smart-dialog").open),"补选范围未移交");
      check($("sm-pending").textContent.includes(targeted.dataset.name),"补选没有保留诊断原因");
      state.ok=state.done=true;return;
    }
    if(f.planar){
      const p=k=>r("xy-"+k),set=(k,v)=>{p(k).value=v;p(k).dispatchEvent(new Event("input",{bubbles:true}));};
      check(!r("xy").hidden,"平面检验入口");
      r("xy").click();await until(()=>!p("edit").disabled,"平面量测");
      change("xy-mode","dependent");set("source","软件测试 · 模拟偏移 3 m 与 4 m");p("frame").click();
      const transfer=new DataTransfer();
      transfer.items.add(new File([f.planar],"check.csv",{type:"text/csv"}));
      p("file").files=transfer.files;p("file").dispatchEvent(new Event("change"));
      await until(()=>p("index").length===6,"量测数量");
      set("limit","4");p("locate").click();await capture("xy-input");
      p("save").click();await until(()=>!p("result").hidden,"平面计算",550);
      state.xy=p("result").textContent.slice(0,180);
      check(state.xy.includes("相关或模拟"),"精度依据有误");await capture("xy-stats");
      const id=p("history").value;
      change("xy-history","");change("xy-mode","relative");
      await until(()=>!p("b").disabled,"加载参照图");
      r("fit").click();await sleep(250);
      set("id","SIM-1");tap(.5,.5);await until(()=>p("column").value!=="","A 图点选");
      p("b").click();await until(loaded,"B 图");check(!p("column").value,"不可复制量测");
      tap(.505,.51);await until(()=>p("column").value!=="","B 图点选");
      await capture("xy-relative");
      p("save").click();await until(()=>!p("result").hidden,"相对检查",550);
      check(p("result").textContent.includes("参照"),"未关联参照图");
      p("back").click();await sleep(200);
      check(p("panel").hidden&&r("point").getAttribute("aria-pressed")==="true","退出检核");
      r("xy").click();await until(()=>!p("edit").disabled,"恢复量测记录");
      change("xy-history",id);await until(()=>!p("result").hidden,"读取旧记录");
      check(p("result").textContent.includes("SIM1"),"点号没有保留");
      p("back").click();r("fit").click();
      if(!f.delivery){r("close").click();state.ok=state.done=true;return;}
    }
    if(f.delivery){
      r("export").click();
      await until(()=>r("export-dialog").open&&!r("export-options").disabled,"导出面板");
      check(r("groups").querySelector("input:disabled:checked"),"主图未锁定");
      const choose=[...r("groups").querySelectorAll("button")].find(b=>b.textContent==="按条件选择"&&!b.disabled);
      if(choose){
        choose.click();
        await until(()=>$("ip-apply")&&!$("ip-apply").disabled,"导出条件匹配");
        $("ip-apply").click();
        await until(()=>!$("image-picker"),"确认选择导出成果");
        check(r("groups").querySelector("input:disabled:checked"),"条件选择不应清除主图");
      }
      if(f.planar){
        check(!r("planar-label").hidden,"平面记录未带入");
        const record=[...r("planar").options].find(o=>o.text.includes("模拟"));
        change("planar",record.value);
        check(!r("xy_points").disabled&&!r("xy_points").checked,"未授权应只含汇总");
        r("more").open=true;r("xy_points").click();check(!r("extras_ack").checked,"点表需确认");
        r("extras_ack").click();r("more").open=false;
      }
      r("output").value=f.delivery;r("output").dispatchEvent(new Event("input",{bubbles:true}));
      await capture("delivery-choose");
      r("preview-export").click();
      await until(()=>!r("export-go").disabled||r("export-note").classList.contains("error"),"检查导出");
      check(!r("export-go").disabled,r("export-note").textContent);
      change("format","none");check(r("export-go").disabled&&r("qgis").disabled,"旧计划应失效");
      change("format","cog");r("preview-export").click();await until(()=>!r("export-go").disabled,"更新预览");
      r("export-go").click();await until(()=>!r("stop-export").hidden,"取消导出按钮");
      r("stop-export").click();await until(()=>r("export-last").textContent.includes("已取消"),"停止导出");
      if(!r("qgis").disabled)r("qgis").click();
      if(!r("contour-opt").hidden)change("contour-m","50");
      const previous=[r("qgis").checked,r("contour-m").value,r("output").value].join("|");
      if(f.planar)check(r("xy_points").checked&&!r("extras_ack").checked,"点位选择与确认分开");
      if(f.planar)r("extras_ack").click();
      r("preview-export").click();await until(()=>!r("export-go").disabled,"重试预览");
      await capture("delivery-ready");
      r("export-go").click();await until(()=>!r("stop-export").hidden,"导出进度");
      r("export-close").click();await sleep(180);check(!r("export-dialog").open,"独立关闭导出");
      r("export").click();await until(()=>!r("export-last").hidden,"恢复进度");
      check(previous===[r("qgis").checked,r("contour-m").value,r("output").value].join("|"),"重新打开应恢复导出选项");
      check(!r("extras_ack").checked,"附件确认不能跨次复用");
      await until(()=>r("export-last").textContent.includes("已核验")||r("export-last").querySelector(".error"),"未完成交付",800);
      check(!r("export-last").querySelector(".error"),r("export-last").textContent);
      await capture("delivery-final");state.export=r("export-last").textContent.slice(0,115);
      r("export-close").click();await sleep(100);
    }
    tap(.5,.5);
    await until(()=>r("readout").textContent.includes("零基"),"查值失败",58);
    check(!r("message").classList.contains("error"),"地图显示出错");
    state.probe=r("readout").textContent.slice(0,135);
    await capture("result-probe");
    if(f.kind==="elevation"){
      for(const style of ["slope","aspect","shade"]){
        change("style",style);
        await until(loaded,"地形分析 "+style);
      }
      await capture("result-shade");
      change("az","312.5");
      await until(loaded,"小数方位角");
      check(!r("message").classList.contains("error"),"有效光源方位被拒绝");
      change("az","361");
      check(r("message").classList.contains("error"),"越界方位应保留上次渲染并说明");
      change("style","values");
      await until(loaded,"原值显示");
      check(r("sunlight").hidden&&!r("message").classList.contains("error"),"错误的光源角阻止切回原图");
      change("style","shade");
      await until(loaded,"恢复阴影显示");
      check(r("az").valueAsNumber===312.5,"应保留上次有效的光源方位");
      change("sun","");
      check(r("message").classList.contains("error")&&loaded(),"光源高度空值不应清空底图");
      change("style","values");await until(loaded,"空值后切回原图");
      check(r("sunlight").hidden&&r("sun").valueAsNumber===45,"恢复合法光源高度");
      r("terrain").click();r("contours").click();
      await until(()=>r("isolines").textContent,"等高线",90);
      await capture("result-contours");
      r("mesh").click();
      await until(()=>Number(r("scene").dataset.frame)>0,"三维网格",110);
      state.terrain=[r("isolines").textContent,r("mesh-details").textContent,r("scene").dataset.engine];
      if(f.software)check(r("scene").dataset.engine==="本地","本地渲染器");
      await capture("result-terrain");
      check(r("surface").clientHeight>112&&r("map").clientWidth>179,"地形布局");
      const canvas=r("scene").querySelector("canvas"),before=Number(r("scene").dataset.frame);
      change("amplitude","2");
      canvas.dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowLeft"}));
      await until(()=>Number(r("scene").dataset.frame)>before&&r("camera").textContent.includes("2×"),"地形旋转");
      if(r("paint").options[2].disabled)change("paint","neutral");else change("paint","fill");
      r("big").click();await sleep(450);
      check(r("stage").classList.contains("wide"),"三维展开");
      const box=canvas.getBoundingClientRect(),details=r("readout").textContent;
      let hit=false;
      for(const [x,y] of [[.52,.54],[.38,.48],[.65,.56],[.55,.62],[.27,.56],[.65,.39],[.5,.45],[.48,.68]]){
        for(const type of ["pointerdown","pointerup"]){
          canvas.dispatchEvent(new PointerEvent(type,{pointerId:18,button:0,clientX:box.left+box.width*x,clientY:box.top+box.height*y,bubbles:true}));
        }
        await sleep(250);
        if(r("readout").textContent!==details&&r("readout").textContent.includes("零基")){hit=true;break;}
      }
      check(hit,"三维回查原值");
      state.hit=r("readout").textContent.slice(0,125);
      await capture("result-terrain-pick");
      r("big").click();r("flat").click();
      r("terrain").click();await sleep(320);
      check(r("topography").hidden&&!r("scene").childElementCount,"清除三维");
      r("fit").click();await sleep(140);
    }
    r("line").click();await sleep(220);
    tap(.36,.47);await sleep(420);tap(.65,.58);
    await until(()=>!r("csv").disabled,"剖面读取",80);
    await capture("result-profile");
    r("point").click();r("versus").click();
    await until(()=>r("change-info").textContent.includes("共同"),"共同范围未返回",95);
    await capture("result-swipe");
    if(f.seams){
      change("run-b",f.seams);
      await until(()=>r("seams"),"接缝对照",850);
      check(r("method").options[3].disabled,"显示图放开定量差分");
      r("seams").querySelector("button").click();
      await until(()=>Number(r("map").dataset.loaded)>1,"接缝图层");
      check(r("method").value==="seams","接缝显示模式");
      check(r("seams").scrollWidth<=r("seams").clientWidth+1,"对照行溢出");
      check(r("right").scrollWidth<=r("right").clientWidth+1,"对照侧栏溢出");
      check(r("change-info").textContent.includes(f.seams.slice(0,8)),"缺少版本标识");
      await capture("result-seams");
      r("seams").querySelector("details").open=true;
      const go=r("seams").querySelector('[data-peak="b-added"]');
      check(go,"缺新增接缝定位");
      go.click();
      await until(()=>r("readout").textContent.includes("B ·")&&r("readout").textContent.includes("A ·"),"两版来源");
      r("readout").scrollIntoView({block:"start"});
      await capture("result-peak-seam");
      state.edge=r("seams").textContent.slice(0,140);
      r("fit").click();
    }
    if(!r("method").options[3].disabled){
      change("method","difference");await until(loaded,"差分渲染");
      await capture("result-diff");
    }
    change("method","changes");await until(loaded,"有值范围渲染");
    r("versus").click();
    r("gaps").click();
    await until(()=>r("issue-rows"),"缺口列表",560);
    const high=[...r("issue-panel").querySelectorAll("details")].find(e=>e.querySelector("summary")?.textContent.includes("高差较大"));
    if(high&&f.kind==="elevation"&&!f.rework){
      high.open=true;high.querySelector("button").click();
      await until(()=>r("readout").textContent.includes("相邻最大高差")&&r("readout").textContent.includes("落点"),"高差位置核验",90);
      check(r("right").scrollWidth<=r("right").clientWidth+1,"查值操作挤出详情栏");
      await capture("result-peak");
      state.peak=r("readout").textContent.slice(0,200);
      high.open=false;
    }
    const issue=document.querySelector("#rv-issue-rows [data-issue]");
    if(issue){
      issue.click();
      await until(()=>document.querySelector(".rv-hit")?.textContent.includes("#"+issue.dataset.issue),"定位缺口");
      state.issue=document.querySelector(".rv-hit").textContent.slice(0,180);
      check(r("issue-number"),"报告缺口编号");
      const last=r("issue-number").max;
      r("issue-number").value=last;r("issue-locate").click();
      await until(()=>document.querySelector(".rv-hit h3")?.textContent==="缺口 #"+last,"跨页查报告编号");
    }
    await until(loaded,"缺口地图");
    await capture("result-issue");
    r("issue-visible").click();
    check(r("issue-visible").getAttribute("aria-pressed")==="false","风险显示");
    r("issue-box").click();check(r("issue-box").getAttribute("aria-pressed")==="true","框选开始");
    const target=r("map").querySelector(".ol-viewport");
    const bounds=target.getBoundingClientRect();
    const drag=(kind,x,y)=>{
      target.dispatchEvent(new PointerEvent(kind,{pointerId:7,pointerType:"mouse",button:0,isPrimary:true,
        buttons:kind==="pointerup"?0:1,bubbles:true,clientX:bounds.left+x*bounds.width,clientY:bounds.top+y*bounds.height}));
    };
    drag("pointerdown",.23,.28);drag("pointermove",.58,.69);drag("pointerup",.58,.69);
    await until(()=>r("issue-panel").textContent.includes("框选 ·"),"实际框选核验",230);
    await capture("result-box");
    if(f.rematch){
      check(r("rematch"),"重匹配入口");r("rematch").click();
      check(r("match-pair").length>=2,"像对范围");
      if(!r("match-pair").value)change("match-pair",r("match-pair").options[1].value);
      change("match-method","map_bm");
      check(!r("match-spacing").disabled&&r("match-spacing").required,"预投影格距未启用");
      change("match-method","custom");
      check(r("match-spacing").disabled&&!r("match-custom").closest("fieldset").hidden,"自定义参数未启用");
      change("match-method","local_mgm");
      check(r("match-custom").closest("fieldset").disabled&&r("match-spacing").disabled,"其他算法参数影响本次方法");
      r("fix-plan").click();
      await until(()=>!r("fix-start").disabled||r("readout").querySelector(".error"),"重匹配预演",300);
      check(!r("fix-start").disabled,r("readout").textContent);
      state.branch=r("readout").textContent.slice(-450);
      check(state.branch.includes("其余 1 对"),"未说明影响范围");
      await capture("rematch-preview");
      change("fix-mode","full");check(r("fix-start").disabled,"切换整对应重验");
      change("match-pair",Array.from(r("match-pair").options).filter(o=>o.value)[1].value);
      r("fix-plan").click();
      await until(()=>!r("fix-start").disabled,"整对预演",300);
      check(r("readout").textContent.includes("重匹配第 2 对"),"像对未切换");
      r("close").click();state.ok=state.done=true;return;
    }
    if(f.rework){
      check(r("fix"),"返工入口");r("fix").click();
      if(r("fix-source")&&!r("fix-source").value)change("fix-source",r("fix-source").options[1].value);
      r("fix-plan").click();
      await until(()=>!r("fix-start").disabled||r("readout").querySelector(".error"),"预演",300);
      check(!r("fix-start").disabled,r("readout").textContent);
      await capture("result-rework");
      change("fix-mode",f.kind==="elevation"?"clear":"exclude");
      check(r("fix-start").disabled,"返工改变后旧预演必须失效");
      if(f.start_rework){
        r("fix-plan").click();
        await until(()=>!r("fix-start").disabled,"复验",300);
        r("fix-start").click();
        await until(()=>!r("dialog").open&&$("prod-runs").value!==f.run,"派生版本",300);
        const child=$("prod-runs").value;
        let final;
        for(let i=0;i<150;i++){
          final=await api("tasks/"+f.task+"/production/"+child);
          if(["failed","succeeded","cancelled","interrupted"].includes(final.status))break;
          await sleep(600);
        }
        check(final.status==="succeeded",final.error||final.status);
        await window.productionUI.showRun(child);
        const compare=document.querySelector(".rv-evidence button");
        check(compare,"缺少回看父版");compare.click();
        await until(()=>r("run-b").value===f.run&&r("change-info").textContent.includes("共同"),"父版对比");
        await capture("result-compare-parent");r("close").click();
        state.revision=child;state.ok=state.done=true;return;
      }
    }
    if(f.smart){
      const open=Array.from(r("issue-panel").querySelectorAll("button")).find(e=>e.textContent==="补选影像");
      check(open,"没有补选按钮");open.click();
      await until(()=>$("smart-dialog").open&&!$("sm-focus").hidden,"补选范围未转交");
      $("sm-run").click();
      await until(()=>!$("sm-run").disabled&&!$("sm-review").hidden,"局部补选",200);
      check($("sm-review").textContent.includes("局部补选"),"未标明局部覆盖");
      await capture("result-supplement");
      $("sm-apply").click();
      await until(()=>!$("sm-current").hidden&&!$("sm-run").disabled,"保存补选",200);
      check($("sm-current").textContent.includes("局部补选")&&!$("sm-focus").hidden,"保存后丢失原补选范围");
      await capture("result-saved");$("smart-close").click();
      state.ok=state.done=true;return;
    }
    r("gaps").click();
    check(r("issue-panel").hidden&&!r("layers").hidden,"退出缺口");
    r("close").click();
    check(!r("dialog").open&&!r("map").querySelector("canvas"),"关窗后地图未释放");
    state.ok=true;
  }catch(error){state.ok=false;state.error=String(error);state.trace=error.stack;}
  state.done=true;
})();
