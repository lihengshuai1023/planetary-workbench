(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,original=api;
  const originalConfirm=window.confirm,originalAlert=window.alert;
  let prompt="",warning="",accepted=false,calls=0;
  const check=(ok,reason)=>{if(!ok)throw Error(reason+" / "+$("status").textContent+" / "+prompt);};
  const wait=async(test,reason)=>{
    for(let i=0;i<120;i++){if(test())return;await new Promise(done=>setTimeout(done,30));}
    check(false,reason);
  };
  const visible=button=>button.getClientRects().length;
  const open=async id=>{await openTask(id);window.workbenchView.show("input-panel");};
  async function paging(){
    const request=api,next=$("catalog-next");
    let attempts=0,resume;
    api=async(path,...args)=>{
      if(path.includes("/catalog-page?")&&++attempts===1)throw Error("暂时无法读取下一页");
      if(attempts===2&&path.includes("/catalog-page?"))await new Promise(resolve=>{resume=resolve;});
      return request(path,...args);
    };
    next.click();
    await wait(()=>$("status").textContent.includes("暂时无法"),"翻页出错");
    check(!next.disabled&&!catalogPage.offset,"失败保留当前页并允许重试");
    next.click();next.click();
    await wait(()=>resume,"再次读取下一页");
    check(attempts===2&&next.disabled,"连续点击造成跳页");
    resume();await wait(()=>catalogPage.offset===1,"重试未从原页前进");
    check($("catalog-summary").textContent.includes("2/3")&&!$("status").classList.contains("error"),"未标明页数或旧错误残留");
    api=request;$("catalog-prev").click();
    await wait(()=>catalogPage.offset===0,"返回上一页");
    let release;
    api=async(path,...args)=>{
      if(path.endsWith("/availability"))await new Promise(resolve=>{release=resolve;});
      return request(path,...args);
    };
    $("check-page").click();
    await wait(()=>release,"检查文件");
    await open(f.other);const before=$("status").textContent;
    release();await new Promise(done=>setTimeout(done,220));
    check(before===$("status").textContent&&!$("check-page").disabled,"上一任务检查结果覆盖新任务");
    api=request;await open(f.task);
  }
  async function unlink(){
    const more=document.querySelector('[aria-controls="catalog-more"]'),button=$("catalog-unlink");
    check(visible(more)&&!visible(button),"移除操作没有独立收起");
    more.click();
    check(visible(button)&&button.textContent==="从本任务移除 3 项","移除范围不可见");
    prompt=warning="";button.click();
    await wait(()=>!selectionPending,"移除未结束");
  }
  async function filter(){
    $("catalog-search").value="alpha";
    $("catalog-search-form").requestSubmit();
    await wait(()=>catalogPage.matched===1,"筛选未生效");
  }
  window.confirm=text=>{prompt=text;return accepted;};
  window.alert=text=>{warning=text;};
  api=async(path,method,body)=>{
    // 用每页一项的小列表模拟跨页，无需导入百份文件。
    if(path.includes("/catalog-page?"))path+="&limit=1";
    if(path.endsWith("/catalog-unlink"))calls++;
    return original(path,method,body);
  };
  try{
    await open(f.task);
    await paging();
    check($("deck").dataset.focus==="list"&&!visible($("map")),"无足迹时应优先显示列表");
    check(!visible($("local-camera"))&&!visible($("local-pairs")),"相机操作应收起");
    $("catalog-focus").click();
    check(visible($("map")),"手动显示地图");
    await loadCatalog();
    check(visible($("map")),"刷新不应覆盖手动分栏");
    $("catalog-focus").click();
    check($("catalog-clear-all").textContent==="取消全部勾选","常用栏文案");
    await unlink();
    check(prompt.includes("涉及 3 页")&&prompt.includes("其他页 2 项")&&prompt.includes("筛选外 0 项"),"跨页计数");
    await filter();await unlink();
    check(prompt.includes("筛选外 2 项")&&prompt.includes("本页 1 项")&&prompt.includes("磁盘原文件"),"筛选范围或保留规则遗漏");
    check(!calls&&catalogPage.total===3&&catalogPage.selected===3,"取消移除改变引用或勾选");
    $("catalog-clear-all").click();
    await wait(()=>!selectionPending&&!catalogPage.selected,"取消勾选失败");
    check($("catalog-export").disabled,"没有勾选仍可导出空清单");
    check(!calls&&catalogPage.total===3&&$("catalog-unlink").disabled,"取消勾选误移除引用");
    await open(f.other);await filter();await unlink();
    check(!prompt&&warning.includes("参考 DEM")&&warning.includes("筛选外 2 项")&&!calls,"漏掉筛选外绑定的地形");
    await open(f.task);$("catalog-select-all").click();
    await wait(()=>!selectionPending&&catalogPage.selected===3,"恢复全部勾选");
    await filter();accepted=true;await unlink();
    check(calls===1&&!catalogPage.total,"移除范围不符");
    check($("check-page").disabled&&$("catalog-export").disabled,"无文件仍可检查或导出");
    state.ok=true;
  }catch(error){state.error=String(error);state.stack=error.stack;}
  finally{api=original;window.confirm=originalConfirm;window.alert=originalAlert;state.done=true;}
})();
