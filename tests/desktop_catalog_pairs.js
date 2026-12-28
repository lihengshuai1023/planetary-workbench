// Only the camera solution, saved grouping and preflight are synthetic.
// Local catalog, checkbox changes, draft persistence and production form use the app.
(async()=>{
  const f=window.archiveFixture,t=window.archiveTest={prompts:[],checks:[]},ui=window.productionUI;
  const request=api,ask=window.confirm,el=k=>$("prod-"+k);
  const view=()=>$("workspace").dataset.view,notice=()=>$("status").textContent;
  const check=(v,why)=>{if(!v)throw Error([why,view(),notice(),el("hint").textContent].join(" / "));};
  async function until(fn,why){
    for(let i=0;i<160;i++){if(fn())return;await new Promise(resolve=>setTimeout(resolve,40));}
    check(false,why);
  }
  async function capture(name){
    if(!f.snapshots)return;
    t.capture=name;await until(()=>!t.capture,"界面留存超时");
  }
  function press(button){
    check(button&&!button.disabled&&button.getClientRects().length,"按钮不可用 "+(button?.id||button?.textContent));
    button.scrollIntoView({block:"nearest"});button.click();
  }
  function go(id){
    if(view()===id)return;
    if($("sidebar").hidden)press($("toggle-tasks"));
    press(document.querySelector('[data-section="'+id+'"]'));
    check(view()===id,"没有进入 "+id);
  }
  async function preview(){
    const n=t.checks.length;
    press(el("plan"));
    await until(()=>t.checks.length===n+1&&!el("start").disabled&&!el("queue").disabled,"检查方案未完成");
    return t.checks[n];
  }
  async function draft(){
    await ui.flushDraft();
    await until(()=>!ui.unsaved(),"草稿未保存");
    return request("tasks/"+f.task+"/production/draft");
  }
  let importing=false,accept=false,failOnce=false;
  api=async(path,method,body)=>{
    if(importing&&path.endsWith("/analysis/smart-plan"))return f.selection;
    if(failOnce&&path.endsWith("/production/inputs")){
      failOnce=false;throw Error("模拟目录读取失败");
    }
    if(method==="POST"&&path.endsWith("/production/plan"))t.checks.push(body);
    return request(path,method,body);
  };
  window.confirm=question=>{
    if(importing)return question.includes("联合平差相机");
    t.prompts.push(question);return accept;
  };
  try{
    await openTask(f.task);
    go("production-panel");
    check(catalogPage.selected===3&&el("mode").value==="dem","三景目录或任务目标");
    // Leave a different A+C order in the earlier manual pair. It must not
    // reappear between exiting multi-pair mode and accepting the new A+B.
    for(const i of [0,2]){
      const buttons=el("available").querySelectorAll("button");
      press([...buttons].find(b=>b.title.endsWith(f.cameras[i].product_id+".cub")));
    }
    check(ui.pairSources().ids.join()===[f.ids[0],f.ids[2]].join(),"普通双景草稿");
    importing=true;
    check(await ui.useSolution(f.ids,"multi",f.binding,f.cameras,null,f.selection.version),"带入联合平差相机");
    importing=false;
    const method=el("pair-batch").querySelector("select[aria-label='第 2 对正式匹配算法']");
    const limit=el("pair-min_direct"),menu=el("pair-left");
    check(method&&limit&&menu&&el("pair-totals").textContent.includes("主像对 1 · 备用 1"),"主备组未载入");
    method.value="asp_mgm";method.dispatchEvent(new Event("change",{bubbles:true}));
    if(!limit.closest("details").open)press(limit.closest("details").querySelector("summary"));
    limit.value="64";limit.dispatchEvent(new Event("input",{bubbles:true}));
    if(!el("cal").checked)press(el("cal"));
    const before=await preview(),saved=await draft();
    check(saved.form.binding&&before.pairs[1].backup_below===76.5&&before.backup_limits.min_direct===64,
      "联动后的门槛或相机绑定未进入正式方案");
    const unchanged=async()=>{
      check(view()==="input-panel"&&!el("pair-batch").hidden&&!el("start").disabled&&ui.pairSources().binding==="改正相机",
        "拒绝载入后退出了本地输入或解除相机绑定");
      check(menu===el("pair-left")&&menu.isConnected&&method.value==="asp_mgm"&&limit.valueAsNumber===64&&
        el("pair-totals").textContent.includes("主像对 1 · 备用 1"),"编组菜单、方法或门槛丢失");
      check((await draft()).version===saved.version,"取消或拒绝载入后覆盖了原草稿");
    };
    await capture("catalog-pairs-before");
    go("input-panel");
    const load=() => press($("catalog-process"));
    load();
    await until(()=>/3 景.*保留/.test(notice()),"超量没有提示保留原组");
    t.overflow=notice();check(!t.prompts.length,"超量仍询问解除相机");await unchanged();
    await capture("catalog-pairs-overflow");

    const index=products.findIndex(i=>i.id===f.ids[2]);
    check(index>=0,"本地输入中找不到第三景");
    press($("products").children[index].querySelector('input[type="checkbox"]'));
    await until(()=>!selectionPending&&catalogPage.selected===2&&!$("catalog-process").disabled,"取消勾选第三景");
    failOnce=true;load();
    await until(()=>/模拟目录读取失败.*保留/.test(notice()),"读取失败没有提示保留原组");
    t.failure=notice();check(!t.prompts.length,"读目录失败仍询问解除相机");await unchanged();
    load();
    await until(()=>/已取消载入.*保留/.test(notice()),"取消载入没有明确反馈");
    t.cancel=notice();
    check(t.prompts.length===1&&/解除.*清空/.test(t.prompts[0]),"未在唯一确认中说明解除和清空");
    await unchanged();await capture("catalog-pairs-cancel");
    go("production-panel");
    const restored=await preview();
    check(JSON.stringify(before)===JSON.stringify(restored),"取消后实际提交的检查参数改变");
    go("input-panel");accept=true;load();
    await until(()=>view()==="production-panel"&&el("pair-batch").hidden,"确认载入后未切换为双景");
    t.accepted=el("hint").textContent;
    check(/退出编组.*解除.*原件/.test(t.accepted)&&t.prompts.length===2,"重复确认或遗漏了解除提示");
    check(el("start").disabled&&el("queue").disabled&&!ui.pairSources().binding,"切换后仍沿用旧方案");
    const selected=f.ids.slice(0,2).join(),stored=await draft();
    check(!stored.form.binding&&stored.form.order.map(r=>r[0]).join()===selected&&
      ui.pairSources().ids.join()===selected,"保存的本地双景与勾选不一致");
    await capture("catalog-pairs-accepted");
    if(!el("cal").checked)press(el("cal"));
    const pair=await preview();
    check(pair.image_ids.join()===selected&&!pair.camera_solution&&!pair.pairs,"新检查仍使用旧版或旧像对");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  finally{api=request;window.confirm=ask;t.done=true;}
})();
