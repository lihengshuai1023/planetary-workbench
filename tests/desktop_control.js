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
    el("conditions").click();
    $("ip-extension").value="cub";$("ip-extension").dispatchEvent(new Event("change",{bubbles:true}));
    await until(()=>!$("ip-apply").disabled&&$("ip-count").textContent.includes("匹配 1 景"),"按格式选取控制网输入");
    $("ip-apply").click();
    await until(()=>!$("image-picker")&&el("chosen").children.length===1,"控制网输入条件勾选");
    el("all").click();check(el("chosen").children.length===4,"控制网跨页全选可用影像");
    el("clear").click();
    q("#cn-choices input").click();check(el("chosen").children.length===1,"手工选择");
    el("selected").click();
    el("links").querySelector("summary").click();
    el("direct").value="1-3, 2-3";el("direct").dispatchEvent(new Event("input",{bubbles:true}));
    const rows=el("choices").querySelectorAll("input");
    rows[3].click();
    check(el("direct").value==="1-3, 2-3","移除无关影像丢失选对");
    rows[1].click();
    check(el("direct").value==="1-2"&&el("link-update").textContent.includes("移除 1"),"删景后手动连接错位");
    rows[1].click();
    check(el("direct").value==="1-2","追加影像丢失手动连接");
    el("selected").click();
    check(el("direct").value==="1-3","重排影像后连接没有按 ID 对应");
    el("mode").value="manual";el("mode").dispatchEvent(new Event("input",{bubbles:true}));
    el("direct").value="1-1";el("direct").dispatchEvent(new Event("input",{bubbles:true}));
    check(el("neighbors").disabled&&!el("direct").checkValidity(),"仅手动应停用邻景数，且不能选择自身");
    el("mode").value="auto";el("mode").dispatchEvent(new Event("input",{bubbles:true}));
    el("direct").value="";el("direct").dispatchEvent(new Event("input",{bubbles:true}));
    // These unlocated images cannot establish a common area. A useful
    // preview still permits a deliberate manual addition before building.
    el("mode").value="overlap";el("mode").dispatchEvent(new Event("input",{bubbles:true}));
    el("plan").click();
    await until(()=>el("report").open,"无自动候选时应能检查像对");
    check(el("report-body").textContent.includes("没有可尝试")&&el("start").disabled&&!el("plan").disabled,"空计划仍可提交");
    await capture("control-empty");
    click("report-body","加入");
    check(!el("start").disabled&&el("direct").value,"手动补选后未恢复构建");
    check(!el("report-body").textContent.includes("没有可尝试")&&el("report-body").textContent.includes("已加入 1 对"),"仍将旧空计划当成结果");
    await capture("control-updated");
    click("report-body","重新预览");
    await until(()=>el("report").open&&el("report-body").textContent.includes("1 / 6 对"),"没有按新增像对重新预览");
    check(!el("report-body").textContent.includes("修改前"),"重新预览后仍显示过期提示");
    el("report").close();
    el("mode").value="auto";el("mode").dispatchEvent(new Event("input",{bubbles:true}));
    el("direct").value="";el("direct").dispatchEvent(new Event("input",{bubbles:true}));
    el("links").open=false;
    el("normal").querySelector("summary").click();
    el("features").value=750;el("features").dispatchEvent(new Event("input",{bubbles:true}));
    check(el("matching-state").textContent.includes("750"),"设置摘要未更新");
    el("initial-min_views").value=5;
    el("normal").open=el("initial-options").open=false;
    check(!el("setup").checkValidity()&&el("normal").open&&el("initial-options").open,"校验失败应展开全部上级选项");
    el("initial-min_views").value=2;
    el("normal").open=el("initial-options").open=false;
    // 在 WebKit 回到事件循环前，预览应已固定输入与顺序。
    el("plan").click();
    const remove=q("#cn-chosen button");
    check(el("clear").disabled&&remove.disabled&&rows[0].disabled&&el("all").disabled&&el("selected").disabled,
      "匹配预览期间仍能修改输入");
    remove.click();rows[0].click();el("clear").click();
    await until(()=>el("report").open,"预览匹配范围");
    check(el("chosen").children.length===4&&el("report-body").textContent.includes("6 对"),"四景预览与输入不符");
    el("report").close();
    check(!rows[0].disabled&&!remove.disabled&&!el("clear").disabled,"预览完成后仍锁定构网选择");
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
    const graph=id=>$("cng-"+id);
    el("connectivity").click();
    await until(()=>graph("dialog").open&&!graph("body").hidden&&graph("nodes").childElementCount===4,"原网关系未显示");
    check(graph("stage").hidden&&graph("focus").textContent.includes("孤立景"),"原始网没有孤立景提示");
    check(!graph("unknown").hidden&&graph("filter").querySelector('[value="cross"]').disabled,"缺少传感器信息时仍提供跨源判断");
    graph("focus").querySelector("button").click();
    check(graph("focus").textContent.includes("孤立景")&&graph("count").textContent==="0 条连接","孤立景误报有连接");
    await capture("control-connectivity");
    graph("clear").click();
    graph("list").querySelector(".cng-row button").click();
    await until(()=>!graph("dialog").open&&!el("report").open&&el("canvases").children.length===2,"未跳转到量测像对");
    el("grid").click();
    click("summary","质量详情");
    const cs=id=>$("cns-"+id),ready=()=>cs("dialog").open&&!cs("body").hidden;
    const supportChange=(id,value)=>{cs(id).value=value;cs(id).dispatchEvent(new Event("change"));};
    click("report-body","原图分布");
    await until(ready,"原图分布没有打开");
    const supported=[...cs("peer").options].find(o=>o.value&&!o.textContent.includes("· 0 点"));
    if(!supported){
      supportChange("image",1);await until(ready,"换到有拟合点的影像");
    }
    check(cs("info").textContent.includes("最长连续空行")&&q("#cns-list .cns-row"),"未读取原图中的拟合量测");
    check(cs("inspector").scrollWidth<=cs("inspector").clientWidth+1,"支撑列表横向溢出");
    await capture("control-support");
    const peer=[...cs("peer").options].find(o=>o.value&&o.textContent.includes("· 0 点"));
    if(peer){
      supportChange("peer",peer.value);await until(ready,"查看没有关联的对端");
      check(!q("#cns-list .cns-row")&&cs("info").textContent.includes("桥接"),"孤立影像应提示补点");
    }
    supportChange("peer","");await until(ready,"恢复全部拟合点");
    supportChange("divisions",32);await until(ready,"细网格统计");
    cs("view").dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowRight"}));
    cs("view").dispatchEvent(new KeyboardEvent("keydown",{key:"Enter"}));
    await until(()=>ready()&&!cs("add").hidden,"查看一格量测");
    cs("add").click();
    await until(()=>$("cme-dialog").open&&q("#cme-panes [data-field=loading]").textContent.includes("定位像元"),"按所选网格定位补点");
    check(!q("#cme-panes [data-field=sample]").value&&!hasDraft(),"点击网格不应自动增加虚假量测");
    $("cme-close").click();
    click("summary","质量详情");click("report-body","原图分布");await until(ready,"再次打开全景分布");
    if(!q("#cns-list .cns-row")){supportChange("image",1);await until(ready,"换景");}
    const selected=q("#cns-list strong").textContent;
    q("#cns-list .cns-row button").click();q("#cns-list .cns-row button:last-child").click();
    await until(()=>$("cme-dialog").open&&$("cme-code").textContent===selected,"原图分布跳转到量测");
    $("cme-close").click();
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
    const c=k=>$("cme-"+k),windowReady=()=>[...document.querySelectorAll("#cme-dialog [data-field=loading]")].every(n=>n.textContent.includes("定位像元"));
    const field=(n,k)=>document.querySelectorAll("#cme-dialog [data-field="+k+"]")[n];
    const code=el("point").querySelector("strong").textContent;
    const xCoord=()=>Number(el("point").querySelector("details p").textContent.split("　")[1].split(" / ")[0].replaceAll(",",""));
    const zeroX=xCoord();
    el("xy-base").click();
    check(Math.abs(xCoord()-zeroX-1)<.001&&el("point").textContent.includes("从 1 起"),"CSV 坐标与原图相差应为一");
    click("point","原图量测");
    await until(()=>c("dialog").open&&windowReady(),"原图小窗未加载");
    const start=field(0,"sample").valueAsNumber,other=field(1,"sample").valueAsNumber;
    check(Math.abs(start-zeroX)<.006,"切换 CSV 显示不应改变编辑器坐标");
    field(0,"canvas").dispatchEvent(new KeyboardEvent("keydown",{key:"ArrowRight"}));
    check(field(0,"sample").valueAsNumber===start+.1&&field(1,"sample").valueAsNumber===other,"联动时串改了量测");
    check(hasDraft()&&c("save").disabled,"未预览时保存被允许");
    c("undo").click();check(field(0,"sample").valueAsNumber===start&&!hasDraft(),"撤销");
    c("redo").click();c("review").click();
    await until(()=>!c("save").disabled||c("result").classList.contains("error"),"修改检查");
    check(!c("save").disabled,c("result").textContent);
    check(c("dialog").scrollWidth<=c("dialog").clientWidth+1&&c("scroll").scrollWidth<=c("scroll").clientWidth+1,"量测窗口横向溢出");
    await capture("control-measure");
    c("save").click();
    await until(()=>!c("dialog").open&&el("history").options.length===4,"另存量测版本");
    check(el("point").querySelector("strong").textContent===code,"移动失去原点编号");
    check(!el("records").hidden,"没有原图记录入口");
    if(!el("records").open)el("record-label").click();
    await capture("control-reviewed");
    change("edits",code);
    await until(()=>c("dialog").open&&windowReady(),"重开人工点");
    check(field(0,"sample").valueAsNumber===start+.1,"修改未保留");
    c("purpose").value="check";c("purpose").dispatchEvent(new Event("change"));
    c("review").click();await until(()=>!c("save").disabled,"终检留出预览");
    c("save").click();await until(()=>!c("dialog").open&&el("history").options.length===5,"终检留出保存");
    check(el("edits").textContent.includes("终检"),"终检点无法找回");
    check(el("record-label").textContent.includes("留出")&&el("summary").textContent.includes("拟合点"),"留出和拟合点未区分");
    await openTask(f.other);q('[data-section="control-panel"]').click();
    await until(()=>el("add-images")?.getClientRects().length&&!el("choices").querySelector("input"),"切换空白任务");
    check(el("selected").hidden&&el("selected").disabled&&el("find").hidden,"空任务仍有上个任务的影像操作");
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
    click("summary","质量详情");
    const details=el("report-body").textContent;
    check(details.includes("双景只有一条连接")&&details.includes("无需为此增加第三景")&&
      details.includes("未留出终检点")&&!details.includes("补选桥接影像"),"双景连接和终检风险说明不清");
    el("connectivity").click();
    await until(()=>graph("dialog").open&&!graph("body").hidden&&graph("nodes").childElementCount===2,"双景连接图");
    check(graph("summary").textContent.includes("无绕行路径1")&&graph("list").textContent.includes("独立检验")&&
      !graph("list").textContent.includes("寻找绕行连接"),"双景连接图仍要求绕行或丢失单路风险");
    graph("close").click();el("report-close").click();
    el("pair").click();
    check(!el("adjust").hidden,"双景平差入口不可见");
    el("adjust").click();
    await until(()=>$("workspace").dataset.view==="production-panel","控制网导入双景平差");
    check($("prod-bundle").checked&&$("prod-crop-mode").value==="full","双景平差绑定不正确");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
