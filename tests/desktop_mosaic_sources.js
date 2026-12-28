(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,r=name=>$("rv-"+name);
  const text=k=>r(k).textContent;
  function check(value,reason){
    if(!value)throw Error(reason+" · "+text("message")+" · "+text("export-note"));
  }
  async function until(fn,reason){
    for(let i=0;i<200;i++){
      if(fn())return;
      await new Promise(resolve=>setTimeout(resolve,90));
    }
    check(false,reason);
  }
  function change(k,v){
    r(k).value=v;r(k).dispatchEvent(new Event("change",{bubbles:true}));
  }
  try{
    await openTask(f.task);
    const product=$("prod-product"),action=id=>$("prod-product-"+id);
    const adopted=v=>product.textContent.includes("已采用 v"+v);
    async function adopt(v){
      action("adopt").click();
      await until(()=>action("confirm"),"确认采用前未预览");
      action("confirm").click();
      await until(()=>adopted(v),"未显示已采用的版本 "+product.textContent);
    }
    await window.productionUI.showRun(f.peer);
    check(action("adopt"),"未提供采用入口");
    action("adopt").click();
    await until(()=>action("back"),"采用预览");
    action("back").click();
    check(!adopted(1)&&!action("confirm")&&document.activeElement===action("adopt"),"取消预览时版本或焦点错误");
    const original=api;
    // An unrelated preview must never become a live confirm action. A broken
    // save acknowledgement needs a read-back, not another adoption request.
    try{
      for(const mutation of [p=>p.task_id="other",p=>p.product.outputs=[],p=>p.product.outputs[0].sha256="a".repeat(64),
                              p=>p.receipt="",p=>p.old=p.product]){
        api=async(url,method,body)=>{
          const data=await original(url,method,body);
          if(url.endsWith("workflow-product")&&body.action==="preview")mutation(data);
          return data;
        };
        action("adopt").click();
        await until(()=>action("refresh"),"错误的预览未要求刷新");
        check(!action("confirm")&&!adopted(1),"采用了错误的预览");
        action("refresh").click();
        await until(()=>action("adopt")&&!action("adopt").disabled,"刷新后没有恢复采用按钮");
      }
    }finally{api=original;}
    try{
      action("adopt").click();
      await until(()=>action("back"),"测试中断前预览");
      api=async(url,...rest)=>{
        if(url.endsWith("/production/"+f.peer))throw Error("临时读取失败");
        return original(url,...rest);
      };
      await window.productionUI.showRun(f.peer);
      check(!action("confirm")&&!action("adopt"),"详情不可读时不应沿用旧确认框");
    }finally{api=original;}
    await window.productionUI.showRun(f.peer);
    await adopt(1);
    await window.productionUI.showRun(f.run);
    check(adopted(1)&&action("view"),"切换查看自动替换了采用版本");
    try{
      api=async(url,method,body)=>{
        const data=await original(url,method,body);
        if(url.endsWith("workflow-product")&&body.action==="confirm")data.receipt="0".repeat(64);
        return data;
      };
      action("adopt").click();
      await until(()=>action("confirm"),"未显示第二版确认");
      action("confirm").click();
      await until(()=>action("refresh"),"确认回执串版时未阻止重复提交");
      check(!adopted(2)&&!action("confirm")&&action("adopt").disabled,"错误的回执被当作成功");
    }finally{api=original;}
    action("refresh").click();
    await until(()=>adopted(2),"未从已保存的记录恢复第二版");
    const undo=Array.from(product.querySelectorAll("button")).find(b=>b.textContent==="恢复 v1");
    check(undo,"未提供恢复入口");
    undo.closest("details").open=true;undo.click();
    await until(()=>action("confirm"),"恢复前未显示预览");
    action("confirm").click();
    await until(()=>adopted(3)&&$("prod-runs").value===f.peer,"未恢复第一版");
    await window.productionUI.showRun(f.run);
    document.querySelector('button[data-view="'+f.step+'"]').click();
    const loaded=()=>Number(r("map").dataset.loaded)>0;
    await until(()=>r("dialog").open&&loaded(),"成果图未载入");
    r("layers").querySelector('button[data-layer$="/contributors"]').click();
    await until(()=>!r("flag-tools").hidden&&loaded(),"无法叠加实际来源");
    check(r("flag-overlay").checked&&text("flag-over").includes("镶嵌"),"底图类型");
    check(r("flag-filter").options.length===3,"仅应有两个输入景");
    change("flag-filter","2");r("flag-next").click();
    await until(()=>text("readout").includes("实际贡献 1 / 1 景"),"第二景定位");
    check(text("readout").includes("按顺序取首景"),"贡献规则");
    r("flag-overlay").click();
    change("flag-filter","1");r("flag-next").click();
    await until(()=>text("readout").includes("实际贡献 1 / 2 景"),"区分可用与实际采用");
    r("export").click();
    await until(()=>r("export-dialog").open&&!r("export-options").disabled,"交付界面");
    check(!r("comparison-label").hidden&&r("comparison").options.length===2,"版本对照不可选");
    change("comparison",r("comparison").options[1].value);
    change("format","none");
    r("output").value=f.delivery;r("output").dispatchEvent(new Event("input",{bubbles:true}));
    r("preview-export").click();
    await until(()=>!r("export-go").disabled,"附多版本对照组检查");
    check(text("export-note").includes("共同样本"),"未提示附带对照组");
    r("export-go").click();
    await until(()=>text("export-last").includes("已核验")||r("export-last").querySelector(".error"),"交付结果");
    check(!r("export-last").querySelector(".error"),text("export-last"));
    r("export-close").click();r("close").click();state.ok=true;
  }catch(e){state.error=String(e);}
  state.done=true;
})();
