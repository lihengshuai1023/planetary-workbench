(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,original=api;
  const q=s=>document.querySelector(s),el=id=>$("cmd-"+id);
  const check=(ok,text)=>{if(!ok)throw Error(text+" / "+el("message").textContent+" / "+el("preset-error").textContent);};
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const until=async(test,text)=>{for(let i=0;i<120;i++){if(test())return;await sleep(36);}check(false,text);};
  const input=(name,value)=>{el(name).value=value;el(name).dispatchEvent(new Event("input"));};
  const go=()=>q('[data-section="commands-panel"]').click();
  const click=(parent,title)=>[...el(parent).querySelectorAll("button")].find(b=>b.textContent===title).click();
  const command={name:"example",title:"处理影像",category:"影像处理",brief:"离线命令",runnable:true};
  const readonly={name:"inspect",title:"只读命令",category:"基础工具",brief:"查看帮助",runnable:false,reason:"不可直接执行"};
  const asp={name:"asp_example",title:"生成立体结果",category:"立体处理",brief:"离线 ASP 工具",runnable:true,engine:"ASP",panel:"production-panel"};
  const workflow={...readonly,name:"inspect_flow",category:"工作台流程",engine:"workflow"};
  const aspParameters=[
    {name:"IMAGE",mode:"input",suffixes:[".tif"],required:true,group:"输入与输出"},
    {name:"OUTPUT",mode:"output",flag:"-o",prefix:true,required:true,group:"输入与输出"},
    {name:"PIXEL",mode:"value",type:"doubles",count:2,flag:"--single-pixel",group:"坐标",brief:"单个像素",description:"列号和行号"},
    {name:"THREADS",mode:"value",type:"integer",minimum:1,preset:"2",flag:"--threads",group:"计算",brief:"线程数"},
    {name:"ADJUSTMENT",mode:"run",options:["abc"],option_details:[{value:"abc",brief:"ba · 2026 · 2 景"}],group:"平差"},
    {name:"EMPTY",mode:"run",options:[],group:"平差"},
    ...Array.from({length:10},(_,i)=>({name:"OTHER_"+i,mode:"value",flag:"--other-"+i,blocked:"仅供查阅",group:"更多选项"}))
  ];
  const parameters=[
    {name:"FROM",mode:"input",required:true,group:"Files"},
    {name:"LIST",mode:"input",multiple:true,group:"Files"},
    {name:"TO",mode:"output",required:true,group:"Files"},
    {name:"COUNT",mode:"value",type:"integer",minimum:1,required:true,brief:"选择数量",description:"正整数说明"},
    {name:"BOOL",mode:"value",type:"boolean",default:"true"},
    {name:"MODE",mode:"value",options:["A","B"],option_details:[{value:"B",brief:"说明",inclusions:["COUNT"]}]},
    {name:"OFF",mode:"value",blocked:"禁止"},
  ];
  const files=Array.from({length:55},(_,i)=>({id:"item"+i,path:"/demo/input"+i+".cub",selected:i===0,size:4096}));
  files.push({id:"tif",path:"/demo/terrain.TIF",selected:false,size:5641});
  let runs=[],presets=[],registered=false,previewBody=null,failCatalog=false;
  api=async(path,method,body)=>{
    if(path==="tasks/"+f.task+"/catalog-match"&&body?.operation==="count"){
      const ids=files.filter(file=>file.path.includes(body.filters.q)).map(file=>file.id);
      return {matched:ids.length,ids};
    }
    const match=path.match(/^tasks\/([^/]+)\/commands(?:\/(.*))?$/);
    if(!match)return original(path,method,body);
    const [,id,action]=match;
    if(!action&&failCatalog)throw Error("模拟目录读取失败");
    if(!action)return {items:[command,readonly,asp,workflow],inputs:id===f.task?files:[],prefix:"/environment/isis"};
    if(action==="history")return id===f.task?runs:[];
    if(action==="detail/example")return {...command,parameters,description:"演示",examples:["example FROM=input.cub"]};
    if(action==="detail/inspect")return {...readonly,parameters:[],panel:"production-panel"};
    if(action==="detail/asp_example")return {...asp,parameters:aspParameters};
    if(action==="detail/inspect_flow")return {...workflow,parameters:[],panel:"production-panel"};
    if(action==="presets"){if(body)presets=[body];return presets;}
    if(action==="preview"){previewBody=body;return {argv:["example","COUNT="+body.params.COUNT],summary:"输入输出检查完成",token:"ok"};}
    if(action==="start"){
      check(body.token==="ok","预览令牌未提交");
      runs=[{...body,status:"running",id:"run",created_at:new Date().toISOString(),argv:["example"],log:"日志内容",outputs:[]}];
      return runs[0];
    }
    if(action==="run/cancel"){runs[0].status="cancelled";return runs[0];}
    if(action==="run/register"){registered=body.name==="result.cub";return {message:"已登记"};}
    throw Error(path);
  };
  try{
    await openTask(f.task);go();
    await until(()=>el("param-FROM"),"未加载命令表单");
    check(el("param-BOOL").value===""&&el("param-OFF").disabled,"默认值或禁用字段有误");
    q('#cmd-engine [data-engine="ASP"]').click();
    await until(()=>el("param-THREADS"),"ASP 来源筛选失败");
    check(el("list").children.length===1&&el("category").options.length===2,"分类选项或列表混入其他来源");
    check(el("detail").textContent.includes("ASP")&&q("#cmd-detail button"),"ASP 详情缺少来源或流程入口");
    check(el("param-THREADS").value==="2"&&el("param-OUTPUT").placeholder.includes("result"),"建议值或前缀提示丢失");
    check(el("param-OTHER_8").disabled&&!el("param-OTHER_8").closest("details").open,"仅查阅分组状态错误");
    input("param-search","--single-pixel");
    check(q("#cmd-fields .cmd-field:not([hidden]) input")===el("param-PIXEL")&&el("param-PIXEL").closest("details").open,"选项搜索错误");
    input("param-PIXEL","3 4");
    input("param-search","列号");
    check(el("param-count").textContent==="1 / 16 项","未检索说明");
    input("param-search","不存在");
    check(!el("param-empty").hidden,"空参数筛选缺少提示");
    el("param-clear").click();
    el("expand").click();
    check(q("#cmd-fields .cmd-group:not([open])")===null,"分组展开失败");
    el("param-IMAGE").click();
    check(el("picker-list").children.length===1&&el("picker-list").textContent.includes("terrain.TIF"),"没有按允许的扩展名筛选");
    q("#cmd-picker-list input").click();el("picker-apply").click();
    check(el("param-EMPTY").disabled&&el("param-EMPTY").textContent.includes("bundle_adjust"),"无平差成果时未提示");
    check(el("param-ADJUSTMENT").options[1].textContent==="ba · 2026 · 2 景","未显示平差成果名称");
    input("param-ADJUSTMENT","abc");
    el("presets").click();input("preset-name","坐标");el("preset-save").click();
    await until(()=>el("preset-list").querySelector("button"),"ASP 预设保存");
    check(Object.keys(presets[0].params).sort().join(",")==="PIXEL,THREADS","预设包含平差记录或文件");
    click("preset-list","应用");check(el("param-ADJUSTMENT").value==="abc","应用预设改变指定平差");
    input("param-OUTPUT","profile");input("param-search","线程数");
    el("preview").click();await until(()=>!el("start").disabled,"ASP 预览");
    check(previewBody.params.IMAGE==="tif"&&previewBody.params.OUTPUT==="profile"&&previewBody.params.PIXEL==="3 4"&&
      previewBody.params.THREADS==="2"&&previewBody.params.ADJUSTMENT==="abc"&&Object.keys(previewBody.params).length===5,"过滤后丢失已填参数或提交查阅字段");
    el("restore").click();
    check(el("param-THREADS").value==="2"&&!el("param-PIXEL").value&&el("start").disabled,"恢复建议值未重置预览");
    q('#cmd-engine [data-engine="workflow"]').click();
    await until(()=>!$("pipeline-editor").hidden&&q('#cmd-list [data-command="inspect_flow"]'),"流程默认应显示编辑器");
    check(!el("search").getClientRects().length&&!el("reference").open&&
      $("pipeline-search").getClientRects().length,"编辑时只显示添加步骤搜索");
    el("reference").querySelector("summary").click();
    q('#cmd-list [data-command="inspect_flow"]').click();
    await until(()=>el("detail").textContent.includes("工作台流程"),"流程筛选失败");
    check(el("actions").hidden,"只读流程可直接运行");
    q('#cmd-engine [data-engine="ISIS"]').click();
    await until(()=>el("param-FROM"),"切回 ISIS 失败");
    input("search","不存在");check(el("form").hidden,"空查询");
    input("search","只读");await until(()=>el("detail").textContent.includes("不可直接执行"),"只读原因");
    check(el("actions").hidden,"不应运行只读命令");
    input("search","example");await until(()=>el("param-LIST"),"搜索命令");
    el("param-FROM").click();el("picker-next").click();q("#cmd-picker-list input").click();el("picker-apply").click();
    el("param-LIST").click();
    el("picker-all").click();
    check(el("picker-count").textContent.includes("已选 56"),"命令参数没有全选其他页");
    el("picker-clear").click();el("picker-conditions").click();
    $("ip-q").value="input5";$("ip-q").dispatchEvent(new Event("input",{bubbles:true}));
    await until(()=>!$("ip-apply").disabled&&$("ip-count").textContent.includes("匹配 6 景"),"匹配跨页命令输入");
    $("ip-apply").click();
    await until(()=>!$("image-picker")&&el("picker-count").textContent.includes("已选 6"),"按条件选择命令输入");
    el("picker-clear").click();
    q("#cmd-picker-list input").click();el("picker-next").click();q("#cmd-picker-list input").click();el("picker-apply").click();
    input("param-COUNT","3");input("param-TO","result.cub");input("param-MODE","B");
    el("presets").click();input("preset-name","测试参数");el("preset-save").click();
    await until(()=>el("preset-list").querySelector("button"),"预设保存");
    check(Object.keys(presets[0].params).sort().join(",")==="COUNT,MODE","预设包含文件参数");
    el("preset-close").click();input("param-COUNT","5");el("presets").click();
    await until(()=>el("preset-list").querySelector("button"),"预设读取");
    click("preset-list","应用");check(el("param-COUNT").value==="3","预设未应用");
    el("preview").click();await until(()=>!el("start").disabled,"预览命令");
    check(document.activeElement===el("start"),"预览成功后应在运行按钮启用后聚焦");
    check(previewBody.params.FROM==="item50"&&previewBody.params.LIST.join(",")==="item0,item50","分页输入未保留顺序");
    input("param-COUNT","7");check(el("start").disabled,"改参后仍沿用此前的令牌");
    el("preview").click();await until(()=>!el("start").disabled,"重新预览");
    el("start").click();await until(()=>el("history").textContent.includes("日志内容"),"运行历史");
    click("history","停止");await until(()=>el("history").textContent.includes("已取消"),"取消记录");
    runs[0].status="succeeded";runs[0].outputs=[{name:"result.cub",size:123,path:"/output/result.cub",importable:true}];
    el("refresh").click();await until(()=>el("history").textContent.includes("登记到本地输入"),"登记入口");
    click("history","登记到本地输入");await until(()=>registered,"登记结果");
    click("history","复用参数");await until(()=>el("param-COUNT")?.value==="7","复用参数");
    const draft=async()=>{
      q('#cmd-engine [data-engine="workflow"]').click();
      await until(()=>!$("pipeline-editor").hidden,"打开流程草稿");
      const title=$("pipeline-title");title.value="任务专属草稿";title.dispatchEvent(new Event("input"));
      check(window.commandsUI.unsaved(),"独立草稿未标记");
    };
    await draft();
    await openTask(f.other);await openTask(f.task);
    check(!window.commandsUI.unsaved(),"已放弃草稿在返回原任务时复活");
    go();await until(()=>el("param-FROM"),"返回原任务命令库");
    await draft();
    await openTask(f.other);failCatalog=true;go();
    await until(()=>el("message").textContent.includes("模拟目录读取失败"),"目录加载错误");
    check(el("browser").inert&&!q("#pipeline-list .pipeline-entry")&&!$("pipeline-title").value,"读取失败时泄漏了旧任务草稿");
    failCatalog=false;el("refresh").click();await until(()=>el("param-FROM"),"重试切换任务");
    check(!el("browser").inert,"读取恢复后命令库仍被锁定");
    el("param-FROM").click();check(!q("#cmd-picker-list input"),"输入串任务");
    el("picker-close").click();el("runs").click();await until(()=>el("history").textContent.includes("尚未"),"历史串任务");
    state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{api=original;state.done=true;}
})();void 0;
