(async()=>{
  const state=window.archiveTest={},q=s=>document.querySelector(s),wait=ms=>new Promise(r=>setTimeout(r,ms));
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const visible=e=>!!e?.getClientRects().length;
  async function until(test,step){
    for(let i=0;i<180;i++){
      if(state.jsError)throw Error(state.jsError);
      if(test())return;
      await wait(40);
    }
    throw Error(step+" · "+$("status").textContent);
  }
  function click(id){
    const e=typeof id==="string"?$(id):id;
    check(visible(e)&&!e.disabled,"入口不可用 "+(e?.id||id));
    e.scrollIntoView({block:"nearest"});e.focus();e.click();
  }
  function edit(id,value){
    const field=$(id);
    field.value=value;
    for(const type of ["input","change"])field.dispatchEvent(new Event(type,{bubbles:true}));
  }
  const route=()=>$("create-form").elements.start.value;
  const nav=id=>{
    if($("sidebar").hidden)click("toggle-tasks");
    click(q('[data-section="'+id+'"]'));
  };
  const closeImport=()=>click(q('[data-close="region-dialog"]'));
  function upload(){
    const file=new DataTransfer();
    const polygon={type:"Polygon",coordinates:[[[340,-85],[350,-85],[345,-80],[340,-85]]]};
    file.items.add(new File([JSON.stringify(polygon)],"边界.geojson",{type:"application/json"}));
    $("region-file").files=file.files;
    $("region-file").dispatchEvent(new Event("change"));
    edit("region-longitudes","360");click("confirm-moon");
  }
  const original=api,confirmations=[];
  window.confirm=msg=>{confirmations.push(msg);return false;};
  addEventListener("error",e=>state.jsError=e.message);
  addEventListener("unhandledrejection",e=>state.jsError=String(e.reason));
  try{
    await until(()=>!$("welcome-create").disabled,"首页");
    check(["welcome-create","welcome-search","welcome-local"].every(id=>visible($(id))),"首页缺少起点");
    click("welcome-search");edit("create-goal","stereo_dem");
    check(route()==="search"&&$("goal-hint").textContent.includes("两景"),"检索起点与任务说明");
    click("cancel-create");
    check(document.activeElement===$("welcome-search"),"取消未返回原入口");
    click("welcome-create");
    check(route()==="study"&&$("create-goal").value==="catalog","取消不应携带旧设置");
    click("cancel-create");click("welcome-local");edit("create-name","本地整理");click("create-submit");
    await until(()=>$("catalog-dialog").open&&visible($("input-panel")),"本地起点");
    click(q('[data-close="catalog-dialog"]'));nav("study-panel");
    click("import-region");upload();closeImport();
    if(!$("task-fields").open)click(q("#task-fields summary"));
    edit("name","改名草稿");click("new-task");
    check(!confirmations.length,"只打开新建表单时不应放弃旧草稿");
    edit("create-name","第二批");click("create-submit");
    check(confirmations.length===1&&$("create-dialog").open&&dirty&&$("name").value==="改名草稿","取消切换丢失修改");
    click("cancel-create");click("save");
    await until(()=>!dirty&&!saving&&current.name==="改名草稿","保存改名");
    const firstTask=current.id;

    click("new-task");edit("create-name","第二批");edit("create-goal","stereo_dem");
    click(q('#create-start input[value="search"]'));
    let posts=0,release;
    const gate=new Promise(resolve=>release=resolve);
    api=async(path,method,...args)=>{
      if(path==="tasks"&&method==="POST"){posts++;await gate;}
      return original(path,method,...args);
    };
    try{
      click("create-submit");$("create-form").requestSubmit();
      const allowed=$("create-dialog").dispatchEvent(new Event("cancel",{cancelable:true}));
      check(!allowed&&posts===1&&$("cancel-create").disabled,"重复创建或等待回执时可取消");
    }finally{api=original;release();}
    await until(()=>current?.name==="第二批"&&document.activeElement===$("online-text"),"直达空检索");
    check(!onlineSession&&!onlineBusy&&!visible($("online-table"))&&(await api("tasks")).length===2,"未确认便检索或重复新建");
    state.task=current.id;
    check($("online-region").value==="free"&&!current.region&&!dirty,"未画区应能直接检索");
    click("online-submit");
    await until(()=>visible($("online-validation"))&&document.activeElement===$("online-text"),"空检索需提示任选条件");
    check(!onlineBusy&&!onlineSession,"空白表单不应触发全库查询");
    for(const [key,value] of [["online-start","2023-01-03"],["online-resolution","2"]]){
      const before=onlineSession;
      edit(key,value);click("online-submit");
      await until(()=>!onlineBusy&&onlineSession!==before&&onlinePage?.total_loaded===1,"单条件检索 "+key);
      check(!onlinePage.criteria.use_region&&!onlinePage.region_snapshot&&!dirty,"单条件检索带入了隐含边界");
      click(q('[data-sq-tab="filter"]'));
      check(!visible($("online-coverage"))&&!visible($("online-effective"))&&
         !visible($("online-scene-rate"))&&visible($("online-conditions"))&&
         !$("online-table").classList.contains("sq-hide-5"),"无区应优先展示可用的时间、角度和分辨率");
      check(["dom","dem"].every(k=>{
        const item=q('#online-order option[value="'+k+'"]');
        return item.hidden&&item.disabled;
      })&&!q('#online-order option[value="local"]').disabled,"仅显示本次可用的排序");
      click(q('[data-sq-tab="query"]'));edit(key,"");
    }
    edit("online-text","M013049982");click("online-submit");
    await until(()=>!onlineBusy&&onlinePage?.total_loaded===1,"按编号直接检索");
    const freeSession=onlineSession;
    const containsLayer=source=>!ol.extent.isEmpty(source.getExtent())&&
      ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),source.getExtent());
    click(q("#online-results input"));
    await until(()=>!onlineBusy&&onlinePage.selected_count===1&&containsLayer(editor.searchSource),"唯一结果勾选后足迹可见");
    check(!regionDraft&&!previewId&&!dirty,"勾选不应自动修改范围或开启预览");
    click("smart-list");
    await until(()=>$("smart-dialog").open&&visible($("sm-fix")),"无研究区引导");
    check($("sm-fix").textContent==="设置研究区"&&$("sm-run").disabled&&!visible($("sm-other")),"无研究区时初筛应让位于设置范围");
    click("smart-close");
    check(!dirty&&onlinePage.selected_count===1,"关闭初筛丢失勾选或修改任务");
    edit("online-text","M013049982S");
    api=async(path,method,...args)=>{
      if(path===onlineBase(current.id,null)&&method==="POST")throw Error("SER 影像目录响应超时，请稍后重试。");
      return original(path,method,...args);
    };
    try{
      click("online-submit");
      await until(()=>!onlineBusy&&$("online-status").textContent.includes("仍显示上次检索结果"),"超时应说明仍显示旧结果");
      check($("online-status").textContent.includes("检索影像")&&!$("online-submit").disabled&&
        onlineSession===freeSession&&onlinePage.selected_count===1&&$("online-text").value==="M013049982S","超时后应保留输入和原选择，允许重试");
    }finally{api=original;}
    edit("online-text","M013049982");
    click(q("#online-results input"));
    await until(()=>!onlineBusy&&!onlinePage.selected_count,"取消勾选");
    edit("map-view","north");click(q('#online-results [data-action="locate"]'));
    await until(()=>previewId&&editor.viewKey==="south"&&containsLayer(editor.previewSource),"从另一极预览单景足迹");
    check(!onlinePage.selected_count,"手动预览不改变勾选");
    click("preview-close");edit("map-view","global");
    nav("study-panel");click("import-region");
    check(!$("confirm-moon").checked&&!$("region-file").files.length&&$("region-longitudes").value==="180","文件或坐标确认带入新任务");
    upload();
    let resolve,returned;
    const response=new Promise(r=>resolve=r),finished=new Promise(r=>returned=r);
    api=async(path,...args)=>{
      const value=await original(path,...args);
      if(path==="regions/import"){returned();await response;}
      return value;
    };
    try{
      click(q('#region-form button[type="submit"]'));await finished;closeImport();
    }finally{api=original;resolve();}
    await wait(100);
    check(!dirty&&!regionDraft,"取消后迟到的导入结果覆盖了任务");

    click("has-region");
    const regionInView=()=>{
      const view=editor.map.getView(),extent=editor.source.getExtent();
      return ol.extent.containsExtent(view.calculateExtent(editor.map.getSize()),extent)
        &&Math.max(ol.extent.getWidth(extent),ol.extent.getHeight(extent))/view.getResolution()>100;
    };
    await until(regionInView,"示例范围应自动定位");
    const initialResolution=editor.map.getView().getResolution();
    for(const [key,v] of Object.entries({west:-80,east:-77,south:-88,north:-87})){
      $(key).focus();
      edit(key,String(v));
      check(editor.map.getView().getResolution()===initialResolution,"在四界之间移动时应保留地图视野");
    }
    $("save").focus();
    await until(()=>regionInView()&&editor.map.getView().getResolution()<initialResolution,"填完四界应自动定位新范围");
    edit("map-view","north");click("fit-region");
    await until(()=>editor.viewKey!=="north"&&regionInView(),"从北极视图定位南极区域应切换到可见投影");
    click("search-current-region");
    await until(()=>!onlineBusy&&onlineSession!==freeSession&&onlinePage?.total_loaded===1,"按草稿范围检索");
    const session=onlineSession;
    click(q('[data-sq-tab="filter"]'));
    check(["dom","dem"].every(k=>{
      const item=q('#online-order option[value="'+k+'"]');
      return !item.hidden&&!item.disabled&&item.textContent.includes("覆盖");
    }),"按区检索后恢复按用途排序");
    check(visible($("online-coverage"))&&visible($("online-effective"))&&visible($("online-scene-rate")),
      "切回按范围检索应恢复覆盖率筛选");
    check(dirty&&!current.region&&current.revision===1,"试搜必须保留未保存的范围");
    click("smart-list");
    await until(()=>$("smart-dialog").open&&visible($("sm-alternative")),"按草稿检索应可切换正射初筛");
    click("sm-alternative");
    check(!$("sm-run").disabled&&$("sm-run").textContent==="计算预览","已有检索范围草稿应允许预览");
    edit("sm-mode","stereo");click("smart-close");
    click(q('[data-sq-tab="analysis"]'));
    check($("ef-current-region").textContent==="保存任务"&&$("ef-run").textContent.includes("草稿"),"草稿误标成旧范围");
    click("ef-current-region");
    await until(()=>!saving&&!dirty&&onlinePage?.effective_current,"显式保存并核对研究区");
    check(onlineSession===session&&current.revision===2,"保存相同区域不应换检索");
    click("smart-list");
    await until(()=>$("smart-dialog").open&&visible($("sm-alternative")),"单景高程任务");
    await until(()=>$("smart-saved").hidden,"没有已应用方案时不显示空入口");
    check($("sm-mode").value==="stereo"&&$("sm-run").disabled&&!visible($("sm-schedule")),"单景仍显示不可执行的核验");
    check(!visible($("sm-only"))&&!visible($("sm-targets")),"单景不足时仍展示无效筛选");
    click("sm-alternative");
    check(visible($("sm-only"))&&visible($("sm-targets")),"切到正射后需恢复单景选项");
    check($("sm-mode").value==="single"&&visible($("sm-run"))&&!$("sm-run").disabled&&current.goal==="stereo_dem","正射切换影响任务或无法初筛");
    edit("sm-mode","stereo");click("sm-fix");
    await until(()=>visible($("sq-query"))&&document.activeElement===$("online-text"),"返回原检索条件");
    check($("online-text").value==="M013049982","放宽条件时丢失编号");
    nav("study-panel");click("import-region");upload();click(q('#region-form button[type="submit"]'));
    await until(()=>!$("region-dialog").open&&regionDraft?.kind==="polygon","重新导入");
    click("save");await until(()=>!dirty&&!saving&&current.revision===3,"保存修改过的区域");
    check(onlineSession===session&&!onlinePage.effective_current&&!state.jsError,"真正改变区域后误用历史结果");
    const vertex=q("#vertices input"),before=vertex.value;
    let writes=0;
    api=async(path,method,...args)=>{
      if(path==="tasks/"+state.task&&method==="PUT"){writes++;throw Error("空坐标不应提交");}
      return original(path,method,...args);
    };
    vertex.focus();vertex.value="";vertex.dispatchEvent(new Event("change",{bubbles:true}));
    vertex.dispatchEvent(new KeyboardEvent("keydown",{key:"s",ctrlKey:true,bubbles:true,cancelable:true}));
    await wait(30);
    check(!writes&&vertex.value===""&&$("validation").textContent.includes("顶点"),"空顶点被当作原坐标保存");
    vertex.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true,cancelable:true}));
    check(vertex.value===before&&!vertex.matches(":invalid")&&!dirty,"恢复原顶点失败");

    const other=await original("tasks/"+firstTask);
    let finish;
    const hold=new Promise(done=>finish=done);
    api=(path,...args)=>path==="tasks/"+firstTask?hold:original(path,...args);
    const opening=openTask(firstTask);
    $("task-fields").open=true;edit("name","切换期间编辑");finish(other);
    await opening;
    check(current.id===state.task&&dirty&&$("name").value==="切换期间编辑","迟到的任务覆盖了编辑");
    edit("name",current.name);
    check(!dirty&&!state.jsError,"操作后未恢复原状态");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  finally{api=original;state.done=true;}
})();void 0;
