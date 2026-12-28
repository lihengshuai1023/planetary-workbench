(async()=>{
  const t=window.archiveTest={},f=archiveFixture,original=api;
  const q=s=>document.querySelector(s),delay=ms=>new Promise(r=>setTimeout(r,ms));
  const assert=(ok,label)=>{if(!ok)throw Error(label);};
  const wait=async(fn,label,attempts=160)=>{
    for(let i=0;i<attempts;i++){if(fn())return;await delay(30);}
    throw Error(label+" / "+["cq-description","cq-alert","cq-message","status"].map(id=>$(id).textContent).join(" / "));
  };
  const dialog=$("cq-dialog"),buttons=()=>[$("cq-hold").textContent,$("cq-run").textContent];
  const snap=async name=>{
    const panel=dialog.open?dialog:$("compute-panel");
    assert(panel.scrollWidth<=panel.clientWidth+1,name+" 横向溢出");
    if(!f.snapshots)return;
    await delay(130);t.capture=name;await wait(()=>!t.capture,name);
  };
  const filter=state=>{$("cq-filter").value=state;$("cq-filter").dispatchEvent(new Event("change"));};
  const open=async()=>{
    $("cq-config").click();
    await wait(()=>dialog.open&&$("cq-val-cpu")&&!$("cq-ok").disabled,"读取本机配置");
  };
  const values=()=>({cpu:+$("cq-val-cpu").value,ram_mib:+$("cq-val-ram_mib").value});
  const edit=(key,n)=>{
    const input=$("cq-val-"+key);input.value=String(n);input.dispatchEvent(new Event("input"));
  };
  const path=id=>"tasks/"+id+"/compute/";
  const limits=async id=>(await original(path(id)+"limits","POST",{})).config;
  const save=async()=>{$("cq-ok").click();await wait(()=>!dialog.open,"提交资源设置");};
  const scope=()=>{
    const text=$("cq-fields").textContent;
    return dialog.open&&text.includes("西区")&&text.includes("东区")&&!text.includes("上游")&&
      !text.includes("待复核的计算位置")&&text.includes("隐藏了以下 2 项");
  };
  const shown=()=>[...document.querySelectorAll("#cq-list .cq-title-link")].map(b=>b.textContent);
  const batches=t.batches=[];
  let mode="",finish,posts=0;
  try{
    await openTask(f.task);
    window.workbenchView.showResults();
    await wait(()=>!$("prod-queue-pending").hidden,"显示待办队列");
    $("prod-queue-pending").click();
    await wait(()=>shown().length===5,"从空成果页查看队列");
    filter("live");
    assert($("cq-show-all")&&!shown().length,"空筛选缺少恢复入口");
    $("cq-show-all").click();
    assert(shown().length===5&&$("cq-filter").value==="all","清除筛选时未恢复全部作业");
    window.workbenchView.showResults();
    $("timeline-open").click();
    await wait(()=>q("#timeline-rows [data-source=commands]"),"打开命令记录");
    const row=q("#timeline-rows [data-source=commands]");
    [...row.querySelectorAll("button")].at(-1).click();
    await wait(()=>!$("compute-panel").hidden&&document.activeElement?.textContent==="caminfo","从记录定位队列");
    filter("done");
    q("[data-section=workflow-panel]").click();
    await wait(()=>q("[data-wf=resume]"),"从总览接续");
    q("[data-wf=resume]").click();
    await wait(()=>!$("compute-panel").hidden&&shown().length,"返回队列");
    t.window=[innerWidth,innerHeight];t.shown=shown();t.beforeHold=buttons();
    assert(t.shown.join()==="caminfo"&&t.beforeHold[0].includes("全部排队项（2）"),"全任务范围不明确");
    await snap("queue-filtered");
    api=async(url,method,payload)=>{
      if(url.endsWith("/compute/batch"))batches.push(payload);
      if(url.endsWith("/compute/limits")&&["read-error","uncertain"].includes(mode))throw Error("模拟读取失败");
      if(!url.endsWith("/compute/configure"))return original(url,method,payload);
      posts++;
      if(mode==="reject")throw Error("模拟保存失败");
      const data=await original(url,method,payload);
      if(mode==="delay")await new Promise(resolve=>finish=resolve);
      if(["lost","uncertain"].includes(mode))throw Error("模拟回执丢失");
      return data;
    };
    $("cq-hold").click();
    assert(scope()&&!batches.length,"隐藏项未经确认被暂缓");
    await snap("queue-confirm-hold");
    $("cq-back").click();
    assert(!dialog.open&&!batches.length,"取消后仍然提交");
    $("cq-hold").click();$("cq-ok").click();
    await wait(()=>!dialog.open&&$("cq-summary").textContent.includes("2 项待启动"),"暂缓两项");
    t.afterHold=buttons();
    assert(t.afterHold[1].includes("全部待运行项（2）"),"启动范围计入待复核项目");
    $("cq-run").click();
    assert(scope()&&batches.length===1,"启动清单错位");
    await snap("queue-confirm-start");
    $("cq-close").click();
    assert(!dialog.open&&batches.length===1,"关闭后仍提交启动");
    $("cq-run").click();$("cq-ok").click();
    await wait(()=>!dialog.open&&$("cq-summary").textContent.includes("2 项排队"),"重新启动两项");
    assert(shown().join()==="caminfo","筛选丢失");
    filter("waiting");
    await snap("queue-waiting");
    $("cq-hold").click();
    await wait(()=>!dialog.open&&$("cq-summary").textContent.includes("2 项待启动"),"可见作业直接暂缓");
    $("cq-run").click();
    assert(dialog.open&&!$("cq-fields").textContent.includes("隐藏"),"可见作业提示有误");
    $("cq-ok").click();await wait(()=>!dialog.open&&$("cq-summary").textContent.includes("2 项排队"),"可见作业确认启动");
    assert(batches.map(b=>b.action).join()==="hold,start,hold,start"&&batches.every(b=>
      [...b.ids].sort().join()===[...f.ready].sort().join()),"提交范围偏离清单");

    await open();t.initial=values();mode="delay";
    edit("cpu",3);$("cq-ok").click();
    await wait(()=>finish,"等待已写入的资源设置回执");
    t.pending={backend:(await limits(f.other)).cpu,locked:["back","close","ok","val-cpu","val-ram_mib","val-protect"].every(k=>$("cq-"+k).disabled)};
    $("cq-back").click();$("cq-close").click();$("cq-ok").click();$("cq-form").requestSubmit();
    dialog.dispatchEvent(new Event("cancel",{cancelable:true}));
    assert(dialog.open&&posts===1&&t.pending.locked&&t.pending.backend===3,"等待期间可取消、重复保存或编辑");
    await snap("resources-pending");
    mode="";finish();
    await wait(()=>!dialog.open,"确认已保存");
    await open();t.reopened=values();
    assert(t.initial.cpu===2&&t.reopened.cpu===3,"重开仍为旧 CPU");
    edit("ram_mib",6144);await snap("resources-memory-only");await save();
    t.afterSecond=await limits(f.other);
    assert(t.afterSecond.cpu===3&&t.afterSecond.ram_mib===6144,"修改内存覆盖了 CPU 上限");
    await snap("resources-saved");

    mode="read-error";$("cq-config").click();
    await wait(()=>$("cq-ok").textContent==="重新读取","读取失败后的重试入口");
    assert(!$("cq-val-cpu"),"读取失败后出现可编辑的缓存");
    mode="";$("cq-ok").click();await wait(()=>$("cq-val-cpu"),"读取重试");
    mode="reject";edit("ram_keep_mib",768);$("cq-ok").click();
    await wait(()=>$("cq-alert").textContent.includes("模拟保存失败"),"未显示写入错误");
    assert(!$("cq-back").disabled&&!$("cq-ok").disabled&&!$("cq-val-ram_keep_mib").disabled&&+$("cq-val-ram_keep_mib").value===768,"写入失败后不能继续编辑");
    await snap("resources-retry");
    mode="lost";await save();
    t.readback=await limits(f.other);
    assert(t.readback.ram_keep_mib===768,"写入成功但回执丢失未能核对");
    mode="";await open();edit("ram_mib",5120);
    const base=await limits(f.other);
    await original(path(f.other)+"configure","POST",{...base,cpu:4,expected:base});
    $("cq-ok").click();
    await wait(()=>$("cq-alert").textContent.includes("已变化"),"未识别另一任务的并发更新");
    t.conflict={editor:values(),effective:await limits(f.other)};
    assert(t.conflict.editor.cpu===4&&t.conflict.editor.ram_mib===5120&&t.conflict.effective.cpu===4&&t.conflict.effective.ram_mib===6144&&q(".cq-changed #cq-val-cpu"),"冲突时发生覆盖或丢失编辑");
    await snap("resources-conflict");
    await save();t.afterConflict=await limits(f.other);
    assert(t.afterConflict.cpu===4&&t.afterConflict.ram_mib===5120,"核对后保存错误");
    await open();mode="uncertain";edit("parallel",2);$("cq-ok").click();
    await wait(()=>$("cq-alert").textContent.includes("无法确认"),"同时丢失回执和核对响应时必须明确状态");
    assert(!$("cq-close").disabled,"回执异常后仍锁住窗口");
    $("cq-close").click();mode="";await open();
    assert(+$("cq-val-parallel").value===2,"回执异常后重开未读到最新配置");
    $("cq-back").click();
    if(f.stalled){
      await open();finish=null;mode="delay";edit("parallel",3);$("cq-ok").click();
      await wait(()=>finish&&$("cq-back").textContent==="停止等待","等待过久后应可退出",700);
      assert($("cq-ok").disabled&&$("cq-pending").textContent.includes("不会撤销"),"停止等待的含义不明确");
      await snap("resources-stalled");
      $("cq-back").click();mode="";await open();
      t.afterStop=+$("cq-val-parallel").value;
      edit("cpu",2);finish();await delay(125);
      assert(t.afterStop===3&&dialog.open&&values().cpu===2,"晚到的回执干扰新窗口");
      $("cq-close").click();
    }
    t.ok=true;
  }catch(error){t.error=String(error);t.stack=error.stack;}
  finally{api=original;t.done=true;}
})();void 0;
