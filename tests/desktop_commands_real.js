(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const q=s=>document.querySelector(s),el=id=>$("cmd-"+id);
  const check=(ok,text)=>{if(!ok)throw Error(text+" / "+el("message").textContent+" / "+el("preset-error").textContent+" / "+el("history").textContent.slice(-540));};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(test,text)=>{for(let i=0;i<180;i++){if(test())return;await sleep(60);}check(false,text);};
  const input=(name,value)=>{el(name).value=value;el(name).dispatchEvent(new Event("input"));};
  async function choose(name){
    input("search",name);
    await until(()=>q('[data-command="'+name+'"]'),"命令不可见 "+name);
    q('[data-command="'+name+'"]').click();
    await until(()=>q("#cmd-detail h2")?.textContent===name,"加载参数 "+name);
    check(el("right").scrollWidth<=el("right").clientWidth+1,"参数区溢出");
  }
  async function launch(name){
    el("preview").click();await until(()=>!el("start").disabled,"预览 "+name);
    check(el("argv").textContent.includes(name),"未显示真实命令");
    if(f.queue&&name==="makecube"){
      el("queue").click();
      await until(()=>$("cq-val-priority"),"核对命令已加入队列");
      $("cq-ok").click();
      await until(()=>$("cq-title").textContent==="已加入计算队列","单条命令待确认");
      $("cq-ok").click();
      await until(()=>q(".cq-row [data-act=start]"),"命令待启动");
      q(".cq-row [data-act=start]").click();$("cq-ok").click();
      await until(()=>q(".cq-row [data-state=succeeded]"),"排队生成测试 CUB");
      q(".cq-row [data-act=open]").click();
    }else el("start").click();
    await until(()=>q("#cmd-history article h3")?.textContent===name,"启动 "+name);
    await until(()=>!q("#cmd-history article:first-child .running,#cmd-history article:first-child .queued"),"等待 "+name);
    check(q("#cmd-history article:first-child .succeeded"),"ISIS 运行失败 "+name);
  }
  try{
    await openTask(f.task);q('[data-section="production-panel"]').click();
    $("prod-tune").open=true;q('#prod-tune [data-go="commands-panel"]').click();
    await until(()=>q("[data-command]"),"读取本机命令");
    state.count=el("list").children.length;
    await choose("parallel_stereo");
    check(el("detail").textContent.includes("ASP")&&q("#cmd-detail button"),"立体命令来源或影像处理入口丢失");
    if(!el("actions").hidden)check(el("param-LEFT")&&el("param-RIGHT")&&el("param-OUTPUT"),"立体命令缺少输入或输出前缀");
    await choose("makecube");
    input("param-TO","sample.cub");input("param-SAMPLES","80");input("param-LINES","64");input("param-BANDS","1");input("param-VALUE","42");
    if(f.snapshots){await sleep(280);state.capture="makecube";await until(()=>!state.capture,"截图");}
    el("presets").click();input("preset-name","小影像");el("preset-save").click();
    await until(()=>el("preset-list").querySelector("button"),"创建真实预设");
    el("preset-close").click();
    await launch("makecube");
    q("#cmd-history article .cmd-output button").click();
    await until(()=>el("message").textContent.includes("已登记")&&!q("#cmd-history article .cmd-output button").disabled,"登记真实输出");
    el("browse").click();await choose("crop");el("param-FROM").click();
    await until(()=>q("#cmd-picker-list input"),"读取新登记的影像");
    q("#cmd-picker-list input").click();el("picker-apply").click();
    input("param-TO","subset.cub");input("param-NSAMPLES","28");input("param-NLINES","32");
    if(f.snapshots){await sleep(280);state.capture="crop";await until(()=>!state.capture,"截图");}
    await launch("crop");
    const runs=await api("tasks/"+current.id+"/commands/history");
    check(runs.length===2&&runs[0].outputs[0].size>0,"裁剪输出为空");
    state.outputs=runs.map(run=>run.outputs[0].name);state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
