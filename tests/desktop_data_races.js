(async()=>{
  const f=window.archiveFixture,state=window.archiveTest={},real=api;
  const q=s=>document.querySelector(s),dc=id=>$("dc-"+id),text=id=>dc(id).textContent;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,msg)=>{if(!ok)throw Error(msg+" · "+text("progress")+" · "+$("status").textContent);};
  async function until(test,msg){
    for(let i=0;i<250;i++){if(test())return;await wait(30);}
    check(false,msg);
  }
  async function capture(name){
    if(!f.snapshots)return;
    await wait(160);state.capture=name;await until(()=>!state.capture,"等待截图");
  }
  const select=(id,value)=>{dc(id).value=value;dc(id).dispatchEvent(new Event("change"));};
  const ready=()=>!dc("refresh").disabled;
  async function files(){
    q("[data-section=data-center]").click();
    q("[data-dc=files]").click();
    await until(()=>ready()&&q("#dc-rows input"),"读取文件");
  }
  // 延后已经由本机临时服务返回的响应，保证顺序可复现。
  let blocked,failSync=false,executes=0;
  function delay(test){
    let release;
    const gate=new Promise(done=>release=done);
    return blocked={test,gate,release};
  }
  api=async(path,method,body)=>{
    if(path==="data/execute"){executes++;failSync=true;}
    if(path==="data/page"&&failSync&&body?.include_ids){
      failSync=false;
      throw Error("模拟清理后读取失败");
    }
    const gate=blocked?.test(path,body)?blocked:null;
    if(gate)blocked=null;
    const data=await real(path,method,body);
    if(gate){gate.ready=true;await gate.gate;gate.returned=true;}
    return data;
  };
  try{
    await openTask(f.first);await files();
    check(dc("extra").hidden&&dc("lock").hidden&&dc("preview").hidden,"首次打开不应显示批量操作和全部高级筛选");
    const path=q("#dc-rows .dc-file-path");
    path.click();check(path.getAttribute("aria-expanded")==="true"&&path.scrollWidth<=path.clientWidth+1,"应能展开看完整文件路径");
    path.click();
    dc("more").click();
    select("state","present");
    await until(()=>ready()&&text("more").includes("1"),"条件摘要没有更新");
    dc("more").click();
    check(dc("extra").hidden&&dc("state").value==="present"&&text("more").includes("1"),"收起不清除筛选");
    dc("clear").click();
    await until(()=>ready()&&!dc("state").value&&!text("more").includes("1"),"重置需移除高级过滤条件");
    const filter=delay((p,b)=>p==="data/page"&&b.task_id===f.first);
    select("task",f.first);
    await until(()=>filter.ready,"等待第一次筛选");
    select("task",f.second);
    check(dc("all").disabled&&dc("lock").disabled&&q("#dc-rows input").disabled,"等待时仍能勾选旧行");
    filter.release();
    await until(()=>ready()&&text("rows").includes("M013142802"),"未读取最后选择的任务");
    check(dc("task").value===f.second&&!text("rows").includes("M013142801"),"所属任务与列表不一致");
    dc("all").click();
    check(!dc("lock").hidden&&!dc("preview").hidden,"勾选后应显示锁定和预览入口");
    dc("lock").click();
    await until(()=>ready()&&text("help").includes("手动锁定 1"),"锁定最新筛选");
    const locked=await real("data/page","POST",{cleanup:"locked"});
    check(locked.matched===1&&locked.items[0].name==="M013142802SE.cub","锁定误作用于其他任务");
    dc("unlock").click();
    await until(()=>ready()&&dc("unlock").disabled,"解除锁定");
    dc("clear-checked").click();dc("clear").click();
    await until(ready,"重置筛选");
    select("cleanup","cache");await until(()=>ready()&&q("#dc-rows input"),"查看可清理文件");
    dc("all").click();
    const preview=delay(p=>p==="data/preview");
    dc("preview").click();
    await until(()=>preview.ready,"等待清理预览");
    await openTask(f.second);
    preview.release();await until(()=>preview.returned,"返回旧预览");await wait(60);
    check(!dc("dialog").open&&current.id===f.second,"离开后仍弹出旧清理预览");
    await files();
    check(!dc("task").value&&!dc("cleanup").value&&text("count").includes("已选 0"),"新任务残留旧筛选");
    select("task",f.first);await until(()=>ready()&&text("rows").includes("M013142801"),"旧任务的受保护原片");
    dc("all").click();dc("clear").click();await until(ready,"保留跨筛选勾选");
    select("cleanup","cache");await until(ready,"筛选缓存");
    dc("all").click();
    check(text("help").includes("本页以外的 1 项"),"没有提示跨页选择");
    dc("preview").click();
    await until(()=>dc("dialog").open&&!dc("confirm").disabled,"打开新任务的清理预览");
    dc("confirm").click();dc("confirm").click();
    await until(()=>ready()&&text("dialog-note").includes("刷新失败"),"清理完成后刷新失败的反馈");
    check(executes===1&&text("title").includes("清理记录")&&text("impact").includes("清理 1 项")&&
      dc("confirm").hidden&&dc("repreview").hidden,"误报清理失败或允许重复执行");
    await capture("cleanup-record");
    check(!text("explain").includes("可继续处理"),"尚未刷新就声称可继续处理");
    q("#dc-dialog-note button").click();
    await until(()=>ready()&&!dc("dialog").open&&text("count").includes("匹配 0"),"重新更新索引");
    check(executes===1&&!failSync,"刷新重放了清理操作");

    await openTask(f.empty);
    q("[data-section=control-panel]").click();
    await until(()=>$("cn-add-images"),"空控制网导入入口");
    $("cn-add-images").click();
    const submit=path=>{
      $("catalog-path").value=path;
      $("catalog-path").dispatchEvent(new Event("input"));
      $("catalog-form").requestSubmit();
    };
    const count=()=>document.querySelectorAll("#cn-choices input").length;
    const firstPage=delay(p=>p==="tasks/"+f.empty+"/control");
    submit(f.paths[0]);
    await until(()=>firstPage.ready&&!$("catalog-path").readOnly&&$("catalog-result").textContent.includes("伴随文件"),"第一批部分成功");
    check($("catalog-dialog").open,"部分成功应留在当前导入框");
    submit(f.paths[1]);
    await until(()=>!$("catalog-dialog").open,"补导完成");
    firstPage.release();
    await until(()=>count()===4&&document.activeElement===$("cn-find"),"未合并补导刷新或焦点丢失");
    check(!q("#cn-choices input:checked"),"新影像不应自动勾选");
    await capture("catalog-four");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  finally{api=real;state.done=true;}
})();
