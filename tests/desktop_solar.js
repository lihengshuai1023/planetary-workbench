(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms)),d=k=>$("dt-"+k);
  const check=(ok,label)=>{if(!ok)throw Error([label,d("message").textContent,$("rv-message").textContent].join(" | "));};
  const until=async(fn,label,n=300)=>{for(let i=0;i<n;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(500);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  const update=(k,v)=>{d(k).value=v;d(k).dispatchEvent(new Event("input",{bubbles:true}));};
  async function open(run,button){
    await window.productionUI.showRun(f[run]);
    await until(()=>$(button)&&!$(button).disabled,"无法打开 "+run);
    $(button).click();await until(()=>d("dialog").open,"无设置窗口");
  }
  async function preview(ok,text){
    d("check").click();
    await until(()=>!d("start").disabled||d("message").classList.contains("error"),"检查超时");
    check(ok===!d("start").disabled&&(ok?d("checks"):d("message")).textContent.includes(text),"检查结果 "+text);
  }
  async function layer(button,key,shot){
    button.scrollIntoView({block:"center"});
    button.click();
    await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector(`[data-layer="${key}"][aria-current="true"]`),"图层 "+key);
    if(shot)await snap(shot);
    $("rv-close").click();await wait(200);
  }
  try{
    await openTask(f.task);
    await open("height-fusion","dt-ortho");
    check(d("sun").value==="0","默认主动检查光照");
    update("trace",0);update("sun",2);
    await preview(false,"太阳方向");
    update("sun",240);
    await preview(true,"240 米");
    update("trace",120);
    check(d("start").disabled&&!d("checks").textContent,"参数变更未作废");
    check(d("dialog").scrollWidth<=d("dialog").clientWidth+2,"正射表单截断");
    d("sun").scrollIntoView({block:"center"});await snap("solar-settings");
    d("close").click();
    await open("height-ortho","df-open");
    check(d("sun-guided").disabled&&$("df-sun-note").textContent.includes("重新正射"),"旧版提示");
    d("close").click();
    await open("height-sun","df-open");
    check(!d("sun-guided").disabled&&!d("sun-guided").checked,"可选光照");
    update("blend","adaptive");
    d("sun-guided").click();d("seam-pairs").click();d("transition").click();d("guard-edges").click();
    d("sun-guided").scrollIntoView({block:"center"});await snap("solar-use");
    await preview(true,"光照");
    check(d("checks").textContent.includes("避让亮度突变"),"未带入亮度检查");
    d("close").click();
    for(const role of ["illumination","sun_margin","visibility"]){
      const key="ortho-1/"+role;
      const el=document.querySelector(`[data-evidence="${key}"]`);
      check(el,"缺查验入口 "+key);
      await layer(el,key,"solar-"+role);
    }
    await window.productionUI.showRun(f["sun-guided"]);
    await until(()=>$("df-light-map"),"未找到主景光照");
    await layer($("df-light-map"),"display/illumination","solar-chosen");
    $("df-open").click();await until(()=>d("dialog").open,"另存设置");
    check(d("sun-guided").checked&&d("seam-pairs").checked&&d("transition").checked,"另存设置缺失");
    d("sun-guided").click();
    await preview(true,"跨源过渡");
    check(!d("checks").textContent.includes("光照不明"),"取消光照设置失败");
    d("close").click();
    await window.resultView.show(await api("tasks/"+f.task+"/production/"+f["sun-control"]),"display/product",false,f["sun-guided"]);
    await until(()=>$("rv-switches"),"主景变化未显示",850);
    const switches=$("rv-switches");
    s.changes=switches.textContent;
    check(s.changes.includes("55,700")&&s.changes.includes("待核验 0 格"),"换景统计不符 "+s.changes);
    switches.querySelector("button").click();
    await until(()=>$("rv-method").value==="switches","图层切换失败");
    await wait(1500);await snap("solar-switches");
    switches.querySelector("details").open=true;
    await until(()=>switches.querySelector(".rv-switch-go"),"来源分组");
    check(switches.scrollWidth<=switches.clientWidth+1,"换景列表溢出");
    switches.querySelector(".rv-switch-go").click();
    await until(()=>$("rv-readout").textContent.includes("B · ")&&$("rv-readout").textContent.includes("A · "),"原值及主景");
    s.inspect=$("rv-readout").textContent.slice(0,180);
    const card=$("rv-compared-values");
    check(!card.hidden&&card.textContent.includes("M046499489SE")&&card.textContent.includes("M046513573SE"),"顶部读数遗漏");
    check($("rv-change-info").textContent.includes("光照择优 · A 关闭，B 开启"),"缺少光照差异");
    check(card.getBoundingClientRect().bottom<=$("rv-right").getBoundingClientRect().bottom,"主景对比在视窗外");
    await snap("solar-replaced");$("rv-close").click();
    s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();void 0;
