(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture,ui=window.productionUI;
  const el=key=>$("prod-"+key);
  const assert=(v,msg)=>{if(!v)throw Error(msg+" / "+el("draft-note").textContent);};
  const edit=(key,value,type="input")=>{
    const e=el(key);
    if(typeof value==="boolean")e.checked=value;
    else e.value=value;
    e.dispatchEvent(new Event(type,{bubbles:true}));
  };
  const order=()=>Array.from(el("chosen").querySelectorAll("li span"),s=>s.title.split("/").pop());
  const path="tasks/"+fixture.task+"/production/draft";
  const request=api;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  try{
    window.confirm=()=>true;
    if(fixture.stage==="read"){
      // 首次读取延迟，A → B → A 时第二次读取先完成。迟到的旧表单不得覆盖新表单。
      let release,entered;
      const gate=new Promise(resolve=>release=resolve),started=new Promise(resolve=>entered=resolve);
      api=async(url,...args)=>{
        if(url!==path)return request(url,...args);
        api=request;
        const data=await request(url,...args);
        entered();await gate;
        data.form.values.res="999";
        data.form.grid.dem="999";
        return data;
      };
      const opening=openTask(fixture.task);
      await started;
      await openTask(fixture.other);
      await openTask(fixture.task);
      release();await opening;
    }else await openTask(fixture.task);
    window.workbenchView.show("production-panel");
    if(fixture.stage==="write"){
      edit("mode","camera","change");
      assert(el("trial-line").hidden&&el("adjust").hidden&&el("adjust-note").hidden,"非立体任务不显示双景选项");
      edit("mode","stereo_dom","change");
      assert(el("adjust").parentElement===el("trial-line").parentElement&&!el("adjust-note").hidden&&
        el("adjust-note").textContent.includes("无需先建控制网"),"两个双景开关与自动找点说明应同时展示");
      el("trial").click();
      assert(el("res-title").textContent.includes("正式 DOM")&&el("dem-title").textContent.includes("统计格距")&&
        el("blend-title").textContent.includes("正式")&&el("variants").textContent.includes("多方向匹配"),"试匹配时区分正式设置和统计格距");
      el("trial").click();
      assert(el("dem-title").textContent.includes("DEM")&&el("blend-title").textContent==="重叠区取值","回到正式制图时还原说明");
      edit("mode","dem","change");
      assert(!el("trial").checked&&!el("trial-line").hidden&&!el("adjust").hidden,"新草稿应显示双景选项并保留正式模式");
      el("trial").click();
      const advanced=el("variants").querySelector("details");
      assert(!el("pilot").hidden&&el("method-field").hidden&&el("help").textContent.includes("不生成 DEM"),"试算用途");
      assert(el("help").nextElementSibling===el("pilot")&&el("tiling-label").textContent.includes("只试匹配")&&
        el("res-title").textContent.includes("统计格距"),"试验选项和用途紧邻，统计格距与正式制图明确区分");
      assert(el("zone").value==="center"&&el("size-m").value==="256"&&!advanced.open&&
        el("variants").querySelectorAll("input:checked").length===2&&el("try-asp_bm").checked&&el("try-asp_mgm").checked,
        "首次试算不应跑整区或自动添加额外算法");
      edit("size-m","300");
      el("bundle").click();
      assert(el("adjust-note").textContent.includes("各试窗"),"试算的相对平差范围");
      edit("crop-mode","manual","change");
      assert(!el("trial-scope").hidden&&el("crop-mode").value==="manual","手动窗口不能静默切换");
      el("trial-auto").click();
      assert(el("crop-mode").value==="auto"&&el("trial-scope").hidden,"纠正小窗定位");
      el("trial").click();
      assert(el("pilot").hidden&&!el("method-field").hidden&&el("size-m").value==="300"&&
        el("bundle").checked&&el("adjust-note").textContent.includes("绝对精度"),"返回正式模式保留手填参数");
      el("available").querySelectorAll("button")[1].click();
      el("available").querySelector("button").click();
      edit("crop-mode","manual","change");
      edit("left","1,2,300,300");edit("right","3,4,300,300");
      edit("spice",true);edit("cal",true);edit("bundle",true);
      assert(el("output-scope").value==="images","新建处理默认独立于检索范围");
      edit("output-scope","task","change");
      edit("tiling",true);
      assert(el("tile-policy").value==="0"&&!el("tile-policy").hidden,"启用分块时应默认跟随有效区设置");
      edit("res","5");
      await ui.flushDraft();
      assert(!ui.unsaved()&&el("draft-note").textContent.includes("已保存"),"保存失败");
      assert(el("draft-save").hidden&&!el("draft-clear").hidden,"自动保存后不应重复要求保存");
      // 另一任务在前台时，关闭前也应等候后台任务最后一笔写入。
      let release,finished=false;
      const gate=new Promise(resolve=>release=resolve);
      api=async(url,method,...args)=>{
        if(url===path&&method==="PUT")await gate;
        return request(url,method,...args);
      };
      edit("res","6");
      await openTask(fixture.other);
      const saving=ui.flushDraft().then(()=>finished=true);
      await delay(40);
      const waiting=!finished&&ui.unsaved();
      release();await saving;api=request;
      assert(waiting&&!ui.unsaved(),"切换任务后遗漏后台草稿");
      await openTask(fixture.task);
      assert(el("res").value==="6","切回后最新参数应保留");
      assert(!el("spice").checked&&!el("cal").checked,"跨任务切回时不得恢复授权");
      await openTask(fixture.other);
      api=async(url,...args)=>{
        const data=await request(url,...args);
        if(url===path)data.invalid=[data.form.order[0][0]];
        return data;
      };
      await openTask(fixture.task);api=request;
      assert(order().length===2&&el("plan").disabled&&el("draft-save").disabled&&
        !el("spice").checked&&!el("cal").checked,"切回时应复查旧输入并取消敏感确认");
      await openTask(fixture.other);
      await openTask(fixture.task);
      assert(!el("plan").disabled&&!el("draft-save").disabled&&el("res").value==="6","恢复后允许重新检查");
      // 宿主的关闭前检查应刷新防抖中的最后一次改动。
      edit("res","7");
    }else if(fixture.stage==="relink"){
      assert(el("draft-note").textContent.includes("缺失")&&!el("draft-reload").hidden,"已移除输入应拦住草稿");
      const saved=await api(path);
      await api("tasks/"+fixture.task+"/catalog","POST",{path:fixture.original,recursive:false});
      await loadCatalog();
      assert(el("draft-note").textContent.includes("已恢复")&&!el("draft-reload").hidden&&
        el("draft-settings").hidden&&!order().length,"同一文件恢复后重新核对，不覆盖当前输入");
      const after=await api(path);
      assert(!after.invalid.length&&saved.version===after.version&&!ui.unsaved(),"重核不得重写草稿");
      el("draft-reload").click();
      for(let i=0;i<80&&order().length!==2;i++)await delay(30);
      assert(order().join()==="right.cub,left.cub"&&el("res").value==="7"&&
        !el("spice").checked&&!el("cal").checked,"确认后恢复原顺序与格距，不恢复授权");
    }else if(fixture.stage==="missing"){
      assert(!order().length&&el("plan").disabled,"目录勾选带回失效输入");
      assert(el("draft-note").textContent.includes("缺失")&&!el("draft-settings").hidden&&
        !el("draft-save").hidden&&el("draft-save").textContent.includes("替换"),"缺失输入应明确提示恢复或替换");
      assert(!ui.unsaved(),"不能覆盖含失效输入的原草稿");
    }else{
      assert(order().join()==="right.cub,left.cub","左右顺序");
      assert(el("mode").value==="dem"&&el("res").value==="7"&&el("bundle").checked,"参数");
      assert(!el("trial").checked&&el("size-m").value==="300","重开保留试验宽度，不改变正式模式");
      assert(el("output-scope").value==="task"&&el("tiling").checked&&el("tile-policy").value==="0","恢复裁切范围和分块换算策略");
      assert(el("left").value==="1,2,300,300"&&el("right").value==="3,4,300,300","裁切窗口");
      assert(!el("spice").checked&&!el("cal").checked&&el("start").disabled,"确认不能恢复");
      assert(!ui.unsaved(),"恢复不应改动草稿");
      assert(el("draft-note").textContent.includes("已恢复草稿")&&!el("draft-note").textContent.includes("重新检查"),"草稿状态不能一直要求重查已通过的方案");
      edit("tile-policy","1024","change");
      await ui.flushDraft();
      await openTask(fixture.other);
      assert(!el("chosen").children.length&&el("mode").value==="calibrate","任务隔离");
      await openTask(fixture.task);
      edit("res","6");
      assert(el("tiling").checked&&el("tile-policy").value==="1024","固定边长重开后应按原选择保留");
      edit("res","7");
      await ui.flushDraft();
      const url="tasks/"+fixture.task+"/production/draft",r=await api(url);
      // 另一窗口使用旧版草稿格式，重新读取仍应保留 DEM 手动值。
      delete r.form.grid;
      await api(url,"PUT",{version:r.version,revision:r.revision,form:r.form});
      edit("res","8");
      await ui.flushDraft();
      assert(ui.unsaved()&&el("draft-note").textContent.includes("其他窗口"),"不能覆盖其他窗口");
      el("draft-reload").click();
      for(let i=0;i<40&&el("res").value!=="7";i++)await new Promise(ok=>setTimeout(ok,50));
      assert(el("res").value==="7"&&!ui.unsaved(),"重新读取");
      const next=await api(url);
      await api(url,"PUT",{version:next.version,revision:next.revision,form:{...next.form,target:42}});
      edit("res","9");await ui.flushDraft();
      el("draft-reload").click();
      for(let i=0;i<40&&el("draft-settings").hidden;i++)await new Promise(ok=>setTimeout(ok,50));
      assert(!el("draft-settings").hidden&&el("res").value==="9","生产目标不一致不可覆盖参数");
      el("draft-settings").click();await ui.flushDraft();
      assert(el("res").value==="7"&&!order().length&&el("start").disabled,"仅恢复参数");
      assert(el("output-scope").value==="images"&&!el("tiling").checked&&el("tile-policy").hidden,"过期草稿仅恢复参数时不沿用原裁切和分块");
      el("draft-clear").click();
      await ui.flushDraft();
      assert(el("mode").value==="calibrate"&&!order().length&&!ui.unsaved(),"清除失败");
      // 同窗切回保留相机版本，不执行校验或启动生产。
      const ids=r.form.order.map(item=>item[0]);
      await ui.useSolution(ids,"dem",{id:"a".repeat(32)});
      edit("res","11");await ui.flushDraft();
      await openTask(fixture.other);
      await openTask(fixture.task);
      assert(ui.pairSources().binding==="改正相机"&&el("res").value==="11","切换任务不能解除相机绑定或重置格距");
      // 目标 v1 → v2 → 停用，重新载入单景投影，再切换任务并关窗。
      const targets="tasks/"+fixture.task+"/analysis/targets";
      const initial=await api(targets);
      await api(targets,"POST",{version:initial.version,settings:{...initial.settings,dom_m:3}});
      await openTask(fixture.other);
      await openTask(fixture.task);
      assert(el("draft-note").textContent.includes("生产与验收指标已变更"),"变更目标应提示复核");
      await api(targets,"POST",{version:initial.version+1,settings:null});
      await targetsUI.load(fixture.task);
      await ui.useSelection(ids.slice(0,1),"geometry",4);
      await openTask(fixture.other);
      await ui.flushDraft();
      const latest=await api(path);
      assert(!ui.unsaved()&&latest.form.target===0&&latest.form.values.mode==="geometry"&&
        latest.form.values.res==="4"&&latest.form.order.length===1,"本窗口已确认的草稿不能阻塞新目标保存");
      await openTask(fixture.task);
      el("draft-clear").click();await ui.flushDraft();
    }
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  finally{api=request;}
  t.done=true;
})();void 0;
