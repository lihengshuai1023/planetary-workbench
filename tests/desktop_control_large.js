(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const c=k=>$("cn-"+k),e=k=>$("cme-"+k);
  const check=(ok,text)=>{if(!ok)throw Error([text,c("stage").textContent,c("message").textContent,c("summary").textContent,e("result").textContent].join(" · "));};
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  async function until(fn,text){
    for(let n=0;n<450;n++){if(fn())return;await sleep(100);}
    check(false,text);
  }
  async function capture(name){
    await sleep(220);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截图失败");}
  }
  const search=value=>{c("id").value=value;c("id").dispatchEvent(new Event("input"));};
  try{
    await openTask(f.task);
    window.controlUI.useInputs(f.ids);
    await until(()=>c("chosen").children.length===35,"35 景带入");
    check(c("neighbors").placeholder.includes("6")&&c("plan").hidden&&c("start").textContent.includes("预览"),"多景构建应先预览且入口唯一");
    c("neighbors").value=3;c("normal").open=c("links").open=true;
    c("features").value=900;c("direct").value="1-18";
    c("direct").dispatchEvent(new Event("input",{bubbles:true}));
    c("start").click();await until(()=>c("report").open,"预览像对");
    check(c("report-body").textContent.includes("595 对")&&c("report-body").textContent.includes("手动指定"),"预览错误");
    const add=[...c("report-body").querySelectorAll("button")].find(b=>b.textContent==="加入");
    add.click();check(c("direct").value.includes(","),"手工补边失效");
    check(c("start").textContent.includes("预览")&&!c("start").disabled,"加边应重新预览");
    check(c("report-body").textContent.includes("已加入 1 对"),"未标明旧计划");
    await capture("cn-plan-added");
    c("report-body").querySelector(".cn-plan-changed button").click();
    await until(()=>c("report").open&&!c("report-body").querySelector(".cn-plan-changed"),"在预览内核对补选");
    check(!c("plan").hidden&&c("start").textContent.includes("构建"),"完成预览未恢复构建入口");
    await capture("cn-plan");c("report-close").click();c("start").click();
    await until(()=>!c("review").hidden&&!c("page").hidden&&c("canvases").children.length===35,"分批查看");
    state.summary=c("summary").textContent;
    check(!c("forward").disabled,"没有下一批");
    c("forward").click();
    await until(()=>c("range").textContent.includes("6,001")&&c("point").querySelector("strong"),"下一批未出现");
    const code=c("point").querySelector("strong").textContent;
    search(code);
    await until(()=>c("forward").disabled&&c("point").querySelector("strong")?.textContent===code,"跨批次查找");
    c("pair").click();
    await until(()=>c("canvases").children.length===2&&c("id").value==="","检查当前像对");
    c("grid").click();await until(()=>c("canvases").children.length===35,"返回全网");
    c("new").click();await until(()=>e("dialog").open,"新增点");
    const field=(n,k)=>document.querySelectorAll("#cme-dialog [data-field="+k+"]")[n];
    for(const n of [0,1]){
      field(n,"sample").value=175.125-Number(field(n,"scene").value);
      field(n,"line").value=201.6;
      field(n,"confirm").click();
    }
    check(!e("link").disabled,"不允许确认两景");
    e("link").click();e("review").click();
    await until(()=>!e("save").disabled,"新增检查错误");
    const manual=e("code").textContent;
    e("save").click();
    await until(()=>!e("dialog").open&&c("edits").textContent.includes(manual),"新增未保存");
    search(manual);
    await until(()=>c("point").querySelector("strong")?.textContent===manual,"找不到新增点");
    await capture("cn-large");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
