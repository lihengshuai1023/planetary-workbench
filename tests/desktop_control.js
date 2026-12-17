(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const q=s=>document.querySelector(s),el=id=>$("cn-"+id);
  const check=(ok,text)=>{if(!ok)throw Error(text+" / "+el("message").textContent+" / "+el("stage").textContent+" / "+el("summary").textContent);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(test,text)=>{for(let i=0;i<250;i++){if(test())return;await sleep(48);}check(false,text);};
  const change=(id,value)=>{el(id).value=value;el(id).dispatchEvent(new Event("change"));};
  const click=(id,text)=>[...el(id).querySelectorAll("button")].find(b=>b.textContent.includes(text)).click();
  async function capture(label){
    await sleep(150);
    for(const field of [q(".task-nav"),$("control-panel"),el("canvases"),q(".cn-side")]){
      if(!field.clientWidth)continue;
      check(field.scrollWidth<=field.clientWidth+1,"横向溢出 "+field.className);
    }
    if(f.snapshots){await sleep(780);state.capture=label;await until(()=>!state.capture,"截图");}
  }
  try{
    await openTask(f.task);
    window.controlUI.useInputs(f.pair);
    await until(()=>el("chosen").children.length===2,"带入本地像对");
    el("selected").click();
    check(el("chosen").children.length===4,"已勾选影像没有全部带入");
    el("clear").click();check(el("start").disabled,"空输入允许构建");
    q("#cn-choices input").click();check(el("chosen").children.length===1,"手工选择");
    el("selected").click();el("features").value=750;
    await capture("control-build");
    el("start").click();
    await until(()=>!el("activity").hidden||!el("review").hidden,"开始匹配");
    await until(()=>!el("review").hidden&&el("canvases").children.length===4,"加载完整网络");
    await until(()=>[...document.querySelectorAll("#cn-canvases figcaption")].every(n=>n.textContent.includes("占格")),"加载灰度预览");
    check(el("summary").textContent.includes("孤立影像"),"未报告孤立景");
    check(el("state").value==="kept","初次打开应优先显示保留点");
    state.summary=el("summary").textContent;
    click("summary","质量详情");
    check(el("report").open&&el("report").textContent.includes("P95"),"质量明细");
    el("report-close").click();
    change("state","kept");check(el("point").textContent.includes("保留"),"查看保留点");
    await capture("control-grid");
    el("pair").click();check(el("canvases").children.length===2,"联动像对数量错误");
    el("plus").click();
    await until(()=>[...document.querySelectorAll("#cn-canvases figcaption")].every(n=>n.textContent.endsWith("2×")),"联动缩放");
    const old=el("point").querySelector("strong").textContent;el("next").click();
    check(el("point").querySelector("strong").textContent!==old,"下一点失效");
    click("point","放大定位");await capture("control-pair");
    click("point","标记剔除");check(el("json").disabled&&!el("save").disabled,"手动排除状态");
    check(hasDraft(),"切换任务或关闭窗口时应保护手动标记");
    el("save").click();await until(()=>el("history").options.length===2&&!el("history").disabled,"另存手工排除");
    check(el("summary").textContent.includes("手动剔除 1"),"手工排除未保留");
    check(!hasDraft(),"保存后残留未保存状态");
    el("filter-tab").click();el("thresholds-min_views").value=3;el("thresholds-cell_limit").value=2;
    el("apply").click();await until(()=>el("summary").textContent.includes("预览")&&!el("save").disabled,"重筛预览");
    check(el("history").options.length===2&&el("csv").disabled,"预览污染版本");
    el("save").click();await until(()=>el("history").options.length===3&&!el("csv").disabled,"另存筛选结果");
    check(el("summary").textContent.includes("手动剔除 1"),"重筛丢失人工排除");
    el("grid").click();change("state","rejected");check(el("point").textContent.includes("剔除"),"剔除原因缺失");
    const original=HTMLAnchorElement.prototype.click,create=URL.createObjectURL,downloads=[],blobs=new Map();
    try{
      URL.createObjectURL=function(blob){const url=create.call(URL,blob);blobs.set(url,blob);return url;};
      HTMLAnchorElement.prototype.click=function(){if(this.href.startsWith("blob:"))downloads.push([this.download,this.href]);else original.call(this);};
      for(const format of ["json","csv"]){
        el(format).click();await until(()=>downloads.length&&!el("csv").disabled,"导出 "+format);
        const [name,url]=downloads.pop();check(name==="control-network."+format&&blobs.get(url)?.size>30,"导出内容为空");
        const text=await blobs.get(url).text();
        if(format==="json")check(JSON.parse(text).summary.excluded===1,"JSON 未保留人工排除");
        else check(text.includes("sample_1based,line_1based"),"CSV 坐标约定不明确");
      }
    }finally{HTMLAnchorElement.prototype.click=original;URL.createObjectURL=create;}
    change("history",el("history").options[2].value);
    await until(()=>el("summary").textContent===state.summary,"原版本被覆盖");
    await openTask(f.other);q('[data-section="control-panel"]').click();
    await until(()=>el("choices").textContent.includes("本地输入"),"切换空白任务");
    check(!el("canvases").children.length&&el("review").hidden&&el("inspect-tab").disabled,"任务间串数据");
    await openTask(f.cubes);window.controlUI.useInputs(f.cub_ids);
    await until(()=>!el("start").disabled,"读取双景 CUB");
    el("start").click();
    await until(()=>!el("activity").hidden&&!el("cancel").disabled,"显示停止操作");
    el("cancel").click();
    await until(()=>el("activity").hidden&&!el("start").disabled,"停止构建");
    check(el("history").textContent.includes("取消"),"未保存停止状态");
    el("start").click();
    await until(()=>!el("review").hidden&&el("canvases").children.length===2,"停止后重新构建");
    el("pair").click();
    check(!el("adjust").hidden,"双景平差入口不可见");
    el("adjust").click();
    await until(()=>$("workspace").dataset.view==="production-panel","控制网导入双景平差");
    check($("prod-bundle").checked&&$("prod-crop-mode").value==="full","双景平差绑定不正确");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
