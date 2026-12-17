(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const q=s=>document.querySelector(s),el=id=>$("cmd-"+id);
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(ok,text){
    if(!ok)throw Error(text+" / "+el("message").textContent+" / "+el("preset-error").textContent+" / "+el("history").textContent.slice(-580));
  }
  async function until(test,text){
    for(let i=0;i<180;i++){if(test())return;await sleep(64);}
    check(false,text);
  }
  async function capture(name){
    if(!f.snapshots)return;
    await sleep(200);state.capture=name;
    await until(()=>!state.capture,"截图");
  }
  function input(name,value){el(name).value=value;el(name).dispatchEvent(new Event("input"));}
  function press(parent,title){[...el(parent).querySelectorAll("button")].find(b=>b.textContent===title).click();}
  async function select(name){
    input("search",name);
    const item=q('[data-command="'+name+'"]');
    check(item,"命令不可见 "+name);item.click();
    await until(()=>q("#cmd-detail h2")?.textContent===name,"加载 "+name);
    check(!el("actions").hidden,"命令未开放 "+name);
    for(const id of ["right","browser","actions","list"]){
      const section=el(id);
      check(section.scrollWidth<=section.clientWidth+1,id+" 横向溢出 "+name);
    }
  }
  function choose(name,file){
    el("param-"+name).click();input("picker-search",file);
    check(el("picker-list").children.length===1&&el("picker-list").textContent.includes(file),"找不到 "+file);
    q("#cmd-picker-list input").click();el("picker-apply").click();
  }
  function pair(){
    el("param-IMAGES").click();input("picker-search","texture");
    check(el("picker-list").children.length===2,"未找到两幅纹理影像");
    for(const box of el("picker-list").querySelectorAll("input"))box.click();
    el("picker-apply").click();
  }
  async function preview(){
    el("preview").click();await until(()=>!el("start").disabled,"预览失败");
    return el("argv").textContent;
  }
  async function launch(name,output){
    el("start").click();
    await until(()=>q("#cmd-history article h3")?.textContent===name,"启动 "+name);
    await until(()=>!q("#cmd-history article:first-child .running,#cmd-history article:first-child .queued"),"等待 "+name);
    check(q("#cmd-history article:first-child .succeeded"),"ASP 运行失败 "+name);
    check(q("#cmd-history article:first-child").textContent.includes(output),"缺少结果 "+output);
  }
  try{
    await openTask(f.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>q("#cmd-list [data-source=ASP]"),"缺少 ASP 命令");
    q('#cmd-engine [data-engine="ASP"]').click();
    state.count=el("list").children.length;
    check(!q("#cmd-list [data-source=ISIS]"),"来源筛选失效");
    await select("parallel_stereo");
    check(el("param-LEFT")&&el("param-RIGHT")&&el("param-OUTPUT")&&q("#cmd-detail button"),"立体表单或流程入口缺失");
    check(el("param-ADJUSTMENTS").disabled&&el("param-ADJUSTMENTS").textContent.includes("bundle_adjust"),"未提示可选平差来源");
    input("param-search","--threads");
    check(q("#cmd-fields .cmd-field:not([hidden]) .cmd-flag")?.textContent.includes("--threads"),"搜索命令行选项失败");
    await capture("asp-parameters");
    await select("hillshade");
    choose("IMAGE","terrain1.tif");input("param-OUTPUT","shade.tif");
    input("param-AZIMUTH","315");input("param-ELEVATION","30");
    el("presets").click();input("preset-name","侧光");el("preset-save").click();
    await until(()=>q("#cmd-preset-list button"),"保存 ASP 预设");
    el("preset-close").click();input("param-AZIMUTH","25");
    el("presets").click();await until(()=>q("#cmd-preset-list button"),"载入 ASP 预设");
    press("preset-list","应用");
    check(el("param-AZIMUTH").value==="315"&&el("param-OUTPUT").value==="shade.tif","应用预设破坏输出或未恢复参数");
    const argv=await preview();
    check(argv.includes("--azimuth 315")&&argv.includes("--elevation 30")&&argv.includes("shade.tif"),"ASP 选项格式错误");
    await capture("asp-preview");
    input("param-ELEVATION","35");check(el("start").disabled,"更改参数后仍能执行旧预览");
    await preview();await launch("hillshade","shade.tif");
    q("#cmd-history article .cmd-output button").click();
    await until(()=>el("message").textContent.includes("已登记")&&!q("#cmd-history article .cmd-output button").disabled,"登记 ASP 结果");
    press("history","复用参数");await until(()=>el("param-ELEVATION")?.value==="35","复用 ASP 运行参数");
    check(el("param-IMAGE").textContent==="terrain1.tif","复用时丢失原输入");
    await select("geodiff");
    choose("DEM1","terrain1.tif");choose("DEM2","terrain2.tif");
    input("param-OUTPUT","change");input("param-ABSOLUTE","true");
    const args=await preview();
    check(args.includes("--absolute")&&!args.includes("--absolute true"),"开关渲染错误");
    await launch("geodiff","change-diff.tif");await capture("asp-results");
    el("browse").click();await select("ipmatch");
    check(el("param-FEATURES").disabled&&el("preview").disabled&&el("action-note").textContent.includes("ipfind"),"缺少特征点记录时应提示");
    await select("ipfind");pair();input("param-IP_PER_IMAGE","300");
    await preview();await launch("ipfind","input-001.vwip");
    el("browse").click();await select("ipmatch");pair();
    const options=el("param-FEATURES").options;
    check(options.length===2&&options[1].textContent.includes("ipfind")&&options[1].textContent.includes("2 景"),"未列出上一次提取结果");
    input("param-FEATURES",options[1].value);input("param-OUTPUT","points");
    await preview();await launch("ipmatch","points-input-001__input-002.match");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
