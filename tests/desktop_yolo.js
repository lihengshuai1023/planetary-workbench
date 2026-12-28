(async()=>{
  const state=window.archiveTest={}, f=window.archiveFixture;
  const q=s=>document.querySelector(s),el=id=>$("cmd-"+id);
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(ok,text){
    if(!ok)throw Error([text,el("message").textContent,el("history").textContent.slice(0,550)].filter(Boolean).join(" / "));
  }
  async function until(test,text,ms=9000){
    const end=Date.now()+ms;
    do{if(test())return;await sleep(70);}while(Date.now()<end);
    check(false,text);
  }
  async function capture(name){
    if(!f.snapshots)return;
    await sleep(250);state.capture=name;
    await until(()=>!state.capture,"截图");
  }
  function input(name,value){
    const control=el(name);
    control.value=value;control.dispatchEvent(new Event("input"));control.dispatchEvent(new Event("change"));
    check(control.value===value,"无法设置 "+name);
  }
  function click(root,text){
    const control=[...root.querySelectorAll("button")].find(b=>b.textContent.trim()===text);
    check(control&&!control.disabled,"没有可用的「"+text+"」");control.click();
  }
  function layout(...ids){
    for(const id of ids)check(el(id).scrollWidth<=el(id).clientWidth+1,id+" 横向溢出");
  }
  async function preview(){
    el("preview").click();
    await until(()=>!el("start").disabled,"预览失败");
    layout("browser","right","actions");
    return el("argv").textContent;
  }
  async function launch(name){
    el("start").click();
    const first=()=>q("#cmd-history article");
    await until(()=>q("#cmd-history article h3")?.textContent===name,"等待提交 "+name);
    await until(()=>!first().querySelector(".running,.queued"),"等待运行 "+name,100000);
    check(first().querySelector(".succeeded"),"运行失败 "+name);
    check(!el("message").textContent.includes("已提交"),"运行完成后仍显示提交提示");
    return first();
  }
  try{
    await openTask(f.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>q('[data-command="yolo_crater"]'),"未找到 YOLO 检测程序");
    q('#cmd-engine [data-engine="custom"]').click();
    q('[data-command="yolo_crater"]').click();
    await until(()=>el("param-CONF")&&el("param-IMAGES"),"读取检测参数");
    check(el("param-CONF").value==="0.3"&&el("param-OUTPUT").value==="yolo","建议值未生效");
    el("param-IMAGES").click();
    for(const image of f.images){
      input("picker-search",image);
      check(el("picker-list").children.length===1&&q("#cmd-picker-list input"),"未找到文件 "+image);
      q("#cmd-picker-list input").click();
    }
    el("picker-apply").click();
    input("param-DEVICE","cpu");input("param-DRAW","true");input("param-CONF","0.32");
    layout("browser","list","right");await capture("yolo-input");
    el("param-CONF").closest(".cmd-group").open=true;
    el("param-CONF").closest(".cmd-group").scrollIntoView({block:"start"});
    await capture("yolo-parameters");
    el("presets").click();input("preset-name","CPU 检测");el("preset-save").click();
    await until(()=>q("#cmd-preset-list strong"),"检测预设保存失败");
    const details=q("#cmd-preset-list strong").title;
    check(details.includes("CONF=0.32")&&!details.includes("IMAGES="),"预设缺少置信度或含影像路径");
    el("preset-close").click();
    const cmd=await preview();
    check(cmd.includes("--conf 0.32")&&cmd.includes("--device cpu")&&cmd.includes("--draw"),"预览参数没有生效");
    const run=await launch("yolo_crater");
    check(run.textContent.includes("yolo-summary.csv")&&f.images.every(name=>run.textContent.includes(name)),"缺少检测表或原图关联");
    await capture("yolo-results");
    click(run,"查看标注图");
    await until(()=>!el("image-content").hidden&&el("image").naturalWidth,"标注图未显示");
    layout("image-dialog");await capture("yolo-image");
    el("image-scale").click();check(el("image-content").classList.contains("actual"),"无法查看原尺寸");
    el("image-close").click();
    const csv=[...run.querySelectorAll(".cmd-output")].find(o=>o.textContent.includes("yolo-001.csv"));
    click(csv,"查看表格");
    await until(()=>q("#cmd-table-content th"),"检测表未显示");
    check([...el("table-content").querySelectorAll("th")].map(x=>x.textContent).join(",")==="id,x,y,w,h,conf,r","检测表列名异常");
    await capture("yolo-table");el("table-close").click();
    click(run,"用于撞击坑匹配");
    await until(()=>q("#cmd-param-DETECTIONS input:checked"),"匹配没有选中检测记录");
    check(el("param-IMAGES").textContent.includes("2 个文件")&&el("param-CSV_DIR").disabled,"影像或数据来源没有带入");
    check(el("param-DOMAIN_RANGE").value==="50"&&el("param-OUTPUT").value==="crater","匹配参数没有恢复建议值");
    layout("browser","right","list");await capture("yolo-to-match");
    click(el("param-DETECTIONS"),"清除记录");check(!el("param-CSV_DIR").disabled,"无法切换回外部 CSV");
    input("param-CSV_DIR","/tmp");
    const record=q("#cmd-param-DETECTIONS input");
    check(record.disabled,"检测记录和目录需要互斥");
    input("param-CSV_DIR","");record.click();check(el("param-CSV_DIR").disabled,"重选检测记录后仍能填写 CSV 目录");
    await preview();
    const matched=await launch("matchcrater");
    check(matched.textContent.includes("crater-matches.csv"),"没有输出匹配点表");
    check(matched.textContent.includes("随机步骤"),"自动引导结果应提示重复匹配可能变化");
    await capture("yolo-matched");
    click(matched,"复用参数");
    await until(()=>q("#cmd-param-DETECTIONS input:checked"),"复用匹配没有保留检测记录");
    check(el("param-CSV_DIR").disabled&&el("start").disabled,"复用记录未保留检测表或未要求重新预览");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
