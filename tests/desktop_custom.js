(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const q=s=>document.querySelector(s),el=id=>$("cmd-"+id);
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(ok,text){
    if(!ok)throw Error([text,el("custom-error").textContent,el("message").textContent,
      el("history").textContent.slice(0,450)].filter(Boolean).join(" / "));
  }
  async function until(test,text){
    for(let i=0;i<170;i++){if(test())return;await sleep(45);}
    check(false,text);
  }
  async function capture(name){
    if(!f.snapshots)return;
    await sleep(240);state.capture=name;
    await until(()=>!state.capture,"截图");
  }
  function set(control,value){
    control.value=value;
    control.dispatchEvent(new Event("input"));control.dispatchEvent(new Event("change"));
  }
  const input=(name,value)=>set(el(name),value);
  function row(kind,values){
    el("custom-"+kind).click();
    const last=el("custom-fields").lastElementChild;
    for(const [key,value] of Object.entries(values))set(last.querySelector('[data-key="'+key+'"]'),value);
    return last;
  }
  function choose(name,images){
    el("param-"+name).click();
    for(const image of images){
      input("picker-search",image);
      check(el("picker-list").children.length===1&&el("picker-list").textContent.includes(image),"任务输入缺少 "+image);
      q("#cmd-picker-list input").click();
    }
    el("picker-apply").click();
  }
  async function preview(){
    el("preview").click();
    await until(()=>!el("start").disabled,"命令预览失败");
    check(el("start").getBoundingClientRect().bottom<=el("actions").getBoundingClientRect().bottom,"预览遮挡运行按钮");
    return el("argv").textContent;
  }
  async function launch(name,filename){
    el("start").click();
    const first=()=>q("#cmd-history article");
    await until(()=>q("#cmd-history article h3")?.textContent===name,"等待提交 "+name);
    await until(()=>!first().querySelector(".running,.queued"),"等待运行 "+name);
    check(first().querySelector(".succeeded")&&first().textContent.includes(filename),"命令运行失败 "+name);
  }
  const click=(parent,title)=>[...el(parent).querySelectorAll("button")].find(b=>b.textContent.trim()===title).click();
  function layout(...ids){
    for(const id of ids)check(el(id).scrollWidth<=el(id).clientWidth+1,id+" 横向溢出");
  }
  try{
    await openTask(f.task);
    q('[data-section="commands-panel"]').click();
    await until(()=>q("#cmd-list [data-source=custom]"),"未接入自定义命令");
    q('#cmd-engine [data-engine="custom"]').click();
    await until(()=>q("#cmd-detail h2")?.textContent==="matchcrater","缺少内置 MatchCrater");
    check(!el("custom-actions").hidden&&!q("#cmd-list [data-source=ASP]"),"来源切换失败");
    layout("browser","engine","right","list");
    if(f.sgbm){
      el("custom-add").click();el("custom-sgbm").click();
      await until(()=>el("custom-stereo").checked,"读取密集匹配示例");
      check(el("custom-fields").children.length===6&&!el("custom-contract").hidden,"缺少密集匹配接口说明");
      el("custom-close").click();
    }
    el("custom-add").click();
    check(!el("custom-stereo").checked,"添加普通程序不应选中密集匹配");
    input("custom-program",f.program);input("custom-python",f.python);
    input("custom-name","check");input("custom-title","影像参数检查");input("custom-brief","读取影像字节数与配套文件，记录增益。");
    check(!el("custom-interpreter").hidden,"Python 解释器未展开");
    row("input",{name:"IMAGE",brief:"输入一幅任务影像",suffixes:".tif"});
    row("append",{name:"AUX",type:"file",flag:"--aux",brief:"配套说明",suffixes:".txt"});
    row("append",{name:"GAIN",type:"double",flag:"--gain",brief:"增益",minimum:"0",maximum:"10",preset:"2"});
    row("output",{name:"OUTPUT",flag:"--output",brief:"输出文本",suffixes:".txt"});
    const extra=row("append",{name:"TEMP",type:"boolean",flag:"--temp"});
    extra.querySelector("[data-up]").click();
    check(extra.nextElementSibling,"参数无法移动");
    extra.querySelector("[data-down]").click();
    extra.querySelector("button:last-of-type").click();
    check(el("custom-fields").children.length===4,"参数未移除");
    layout("custom-dialog","custom-form");
    el("custom-form").querySelector(".cmd-custom-body").scrollTop=0;
    await capture("custom-editor");
    el("custom-save").click();
    await until(()=>!el("custom-dialog").open&&el("param-GAIN"),"自定义定义未保存");
    check(el("param-GAIN").value==="2"&&el("param-GAIN").min==="0"&&el("param-GAIN").max==="10","数值范围或默认值不正确");
    click("detail","编辑程序");
    check(el("custom-fields").children.length===4&&el("custom-name").readOnly,"编辑还原参数失败");
    input("custom-brief","检查输入文件大小，并将增益与配套文件内容写入结果。");
    el("custom-save").click();
    await until(()=>el("detail").textContent.includes("检查输入文件大小")&&el("param-GAIN"),"编辑保存失败");
    choose("IMAGE",[f.image]);input("param-AUX",f.aux);input("param-GAIN","3.5");input("param-OUTPUT","result.txt");
    el("presets").click();input("preset-name","增益");el("preset-save").click();
    await until(()=>q("#cmd-preset-list strong"),"保存预设失败");
    check(q("#cmd-preset-list strong").title==="GAIN=3.5","预设含文件引用");
    el("preset-close").click();
    const argv=await preview();
    check(argv.includes("--gain 3.5")&&argv.includes("--aux")&&argv.includes("result.txt"),"参数顺序或预览错误");
    layout("right","actions");await capture("custom-preview");
    await launch("custom_check","result.txt");
    click("history","复用参数");
    await until(()=>el("param-GAIN")?.value==="3.5","复用自定义参数失败");
    check(el("param-AUX").value===f.aux&&el("start").disabled,"复用文件异常或未要求预览");
    if(f.images.length){
      q('#cmd-engine [data-engine="custom"]').click();q('[data-command="matchcrater"]').click();
      await until(()=>el("param-IMAGES")&&el("param-CSV_DIR"),"等待匹配设置");
      choose("IMAGES",f.images);input("param-OUTPUT","crater");input("param-DOMAIN_RANGE","51");
      layout("right","list","browser");
      await capture("crater-parameters");
      input("param-search","匹配参数");
      check(!el("param-DOMAIN_RANGE").closest(".cmd-field").hidden,"无法筛选匹配参数");
      el("param-DOMAIN_RANGE").closest("details").scrollIntoView({block:"start"});
      await capture("crater-settings");
      input("param-search","");el("right").scrollTop=0;
      await preview();await capture("crater-preview");
      await launch("matchcrater","crater-summary.csv");
      check(q("#cmd-history article").textContent.includes("crater-matches.csv"),"未返回候选表");
      const outputs=[...q("#cmd-history article").querySelectorAll(".cmd-output")];
      outputs.find(o=>o.textContent.includes("crater-matches.csv")).querySelector("button").click();
      await until(()=>q("#cmd-table-content th"),"无法查看候选表");
      state.candidates=q("#cmd-table-content tbody").children.length;
      await capture("crater-matches");el("table-close").click();await capture("crater-results");
    }
    el("browse").click();
    q('#cmd-engine [data-engine="custom"]').click();
    const spec={id:"review",title:"导入测试",program:f.program,python:f.python,parameters:[
      {type:"boolean",name:"VERBOSE",flag:"--verbose",preset:"true"},
      {type:"string",name:"MODE",options:["x,y","z"],preset:"x,y"},
    ]};
    const transfer=new DataTransfer();
    transfer.items.add(new File([JSON.stringify(spec)],"custom-command.json",{type:"application/json"}));
    el("custom-json").files=transfer.files;
    el("custom-json").dispatchEvent(new Event("change"));
    await until(()=>el("custom-dialog").open,"没有先核对导入定义");
    check(!q('[data-command="custom_review"]')&&el("custom-name").value==="review","定义未经确认已写入");
    el("custom-save").click();
    await until(()=>el("param-VERBOSE"),"JSON 导入失败");
    check(el("param-VERBOSE").value==="true"&&el("param-MODE").value==="x,y","导入的开关或枚举有误");
    const prompt=window.confirm;
    try{
      window.confirm=()=>true;click("detail","移除");
    }finally{window.confirm=prompt;}
    await until(()=>!q('[data-command="custom_review"]')&&q('[data-command="custom_check"]'),"未移除定义");
    el("runs").click();
    await until(()=>q("#cmd-history article"),"运行记录丢失");
    check(el("history").children.length===(f.images.length?2:1),"导入时启动了命令");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
