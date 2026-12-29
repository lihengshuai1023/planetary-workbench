"use strict";
// 命令定义和实际 argv 均来自后端。浏览器只提交参数和输入产品 ID。
(() => {
  const el = id => $("cmd-" + id);
  const active = run => ["queued","running"].includes(run.status);
  const registering = run => run.status==="succeeded"&&run.auto_register?.active===true;
  const states = {queued:"排队中",running:"运行中",succeeded:"已完成",failed:"失败",cancelled:"已取消",interrupted:"已中断",paused:"已暂停",invalid:"无法核对"};
  const typeNames = {integer:"整数",double:"数值",float:"数值",boolean:"开关",string:"文本",cube:"影像立方体",filename:"文件名",integers:"整数组",doubles:"数值组",srs:"投影定义"};
  const engineOf = item => item.engine||(item.category==="工作台流程"?"workflow":"ISIS");
  const engineLabel = engine => engine==="pipeline"?"自定义流程":engine==="workflow"?"工作台流程":engine==="custom"?"自定义":engine;
  let generation=0, detailTicket=0, historyTicket=0, task=null, timer=null;
  let items=[], inputs=[], byId=new Map(), definition=null, selected=null, sets=[], runs=[];
  let controls=new Map(), preview=null, pending=false, showHistory=false, draft=null;
  const customDrafts=new Map();
  let engine="", groups=[];
  let restorePipeline=false;
  let picker=null, chooserPage=0, checked=new Set(), importing=new Set(), requested=null;
  const path = suffix => "tasks/"+encodeURIComponent(task)+"/commands"+(suffix?"/"+suffix:"");
  const request = (suffix,body) => body===undefined ? api(path(suffix)) : api(path(suffix),"POST",body);
  const live = ticket => generation===ticket && task===current?.id && $("workspace").dataset.view==="commands-panel";
  const line = () => node("div",undefined,"cmd-line");
  function button(label,action,css) {
    const b=node("button",label,css);b.type="button";b.onclick=action;return b;
  }
  function option(value,text){
    const opt=node("option",text);opt.value=value;return opt;
  }
  function message(text="",error=false){
    delete el("message").dataset.handoff;
    delete el("message").dataset.submitted;
    delete el("message").dataset.historyError;
    el("message").hidden=!text;el("message").textContent=text;
    el("message").classList.toggle("error",error);
  }
  function showSubmitted(run){
    queueRun=run.id;
    tab(true);
    message("已提交 "+run.name+"，正在读取运行记录…");
    el("message").dataset.submitted=run.id;
  }
  const report = error => message(error.message||String(error),true);
  const custom=window.createCustomEditor({request,button,option,report,refresh(name){
    const previous=definition?.name;
    clearDetail();draft=null;selected=name;
    if(!name)customDrafts.delete(previous);
    resetFilters();setEngine("custom");
    open();
  }});
  const fileName = file => file.path.split(/[\\/]/).pop();
  const formatArgs = argv => (argv||[]).map(v=>/[\s"']/.test(v)?JSON.stringify(v):v).join(" ");
  const commandLines = run => run.argvs?.length?run.argvs.map(formatArgs).join("\n"):formatArgs(run.argv);
  const fold = title => {const d=node("details");d.append(node("summary",title));return d;};
  const detectionSource = () => definition?.name==="matchcrater"?controls.get("DETECTIONS"):null;
  const pipeline=window.createPipelineEditor({
    request,button,option,formatArgs,getInputs:()=>inputs,getRuns:()=>runs,notice:message,
    register(spec,after){
      custom.prepare(spec,async name=>{
        const loading=open(),ticket=generation;
        await loading;
        if(!live(ticket)||el("browser").inert)return;
        message("已登记 "+name+"。请在流程中核对命令、参数及影像输入，再检查流程。");
        after?.(name);
      });
    },
    activate(){
      clearDetail();selected=null;tab(false);
      el("right").scrollTop=0;
      for(const b of el("list").children)b.setAttribute("aria-current","false");
    },
    refreshInputs(files){
      setInputs(files);
      loadCatalog({notifyProduction:false}).catch(report);
    },
    started:showSubmitted
  });

  const webEnabled=()=>controls.get("WEB")?.p?.single_command_only&&controls.get("WEB").input.value==="true";
  function webConflict(){
    if(!webEnabled())return "";
    if(controls.get("ATTACH")?.input.value==="false")return "WEB 开启时请将 ATTACH 改为默认或开启。";
    const manual=[...controls].filter(([,c])=>c.p.mode==="file"&&c.input.value).map(([key])=>key);
    return manual.length?"WEB 开启时不能同时指定 "+manual.join("、")+"。请清空手动核文件或关闭 WEB。":"";
  }
  function updateActions(){
    const missing=definition?.parameters.find(p=>p.mode==="run"&&p.required&&!p.blocked&&!p.options?.length);
    const issue=detectionSource()?.issue||webConflict();
    el("preview").disabled=pending||!definition?.runnable||!!missing||!!issue;
    el("queue").disabled=el("start").disabled=pending||!preview?.token;
    el("action-note").textContent=issue||(missing?missing.empty_note||"请先准备所需的命令成果。":
      pending?"正在提交…":webEnabled()?"WEB 已开启，执行时会向 ISIS 服务发送影像标签。"+(preview?"":"请先预览。"):
      preview?"请核对命令和文件后再运行。":"预览后可运行，修改参数需重新预览。");
  }
  function invalidate(){
    preview=null;
    if(el("message").dataset.handoff)message();
    el("preview-summary").hidden=el("argv").hidden=true;
    el("argv").textContent=el("preview-summary").textContent="";
    detectionSource()?.sync();
    updateActions();
  }
  // 自定义程序的运行取值只在本任务、本次会话保留。仅修改介绍不影响参数的含义。
  const customKey=info=>JSON.stringify([info.argv_prefix,info.prefix,info.parameters.map(({brief,...p})=>p)]);
  function rememberCustom(){
    if(task!==current?.id||!definition?.spec||!definition.runnable)return;
    const params=readParams(false,true);
    if(definition.parameters.some(p=>(params[p.name]??"")!==suggestedValue(p)))
      customDrafts.set(definition.name,{params,key:customKey(definition)});
    else customDrafts.delete(definition.name);
  }
  function clearDetail(){
    custom.cancelImport();rememberCustom();
    pipeline.hide();
    detailTicket++;definition=null;pending=false;controls.clear();invalidate();
    el("actions").hidden=el("form").hidden=true;
    groups=[];el("param-search").value="";
    el("fields").replaceChildren();el("detail").replaceChildren();
  }
  function setEngine(value){
    if(value!==engine)custom.cancelImport();
    engine=value;
    $("pipeline-library").hidden=engine!=="workflow";
    el("filters").hidden=engine==="workflow";
    const list=el("list"),parent=engine==="workflow"?el("reference"):el("filters").parentElement;
    if(list.parentElement!==parent)parent.append(list);
    el("custom-actions").hidden=engine!=="custom";
    for(const b of el("engine").children)b.setAttribute("aria-pressed",String(b.dataset.engine===engine));
    const scoped=items.filter(item=>!engine||engineOf(item)===engine);
    const categories=[...new Set(scoped.map(i=>i.category).filter(Boolean))].sort((a,b)=>a.localeCompare(b,"zh-CN"));
    const category=el("category").value;
    el("category").replaceChildren(option("","全部分类"),...categories.map(c=>option(c,c)));
    if(categories.includes(category))el("category").value=category;
  }
  function resetFilters(){
    el("search").value=el("category").value="";el("runnable").checked=false;setEngine("");
  }
  function filterList(){
    custom.cancelImport();
    const q=el("search").value.trim().toLocaleLowerCase(),category=el("category").value;
    const scoped=items.filter(c=>!engine||engineOf(c)===engine);
    const filtered=engine==="workflow"?scoped:scoped.filter(c=>(!category||c.category===category)&&
      (!q||[c.name,c.title,c.brief,c.category,engineLabel(engineOf(c))].join(" ").toLocaleLowerCase().includes(q)));
    const matches=engine!=="workflow"&&el("runnable").checked?filtered.filter(c=>c.runnable):filtered;
    // 精确命令名排在包含该名称的脚本和帮助文字之前。
    const rank=c=>c.name===q?0:c.name.startsWith(q)?1:c.name.includes(q)?2:3;
    if(q)matches.sort((a,b)=>rank(a)-rank(b));
    else if(engine==="ASP")matches.sort((a,b)=>Number(b.runnable)-Number(a.runnable));
    el("count").textContent=matches.length+" / "+scoped.length+" 条";
    const list=el("list");
    list.replaceChildren();
    for(const item of matches){
      const b=button("",()=>{if(item.name!==selected||!definition)select(item.name);});
      const title=line(),source=engineOf(item);
      title.append(node("strong",item.name));
      if(!engine)title.append(node("span",source==="workflow"?"流程":engineLabel(source),"cmd-source"));
      b.append(title,node("small",item.title||item.brief||item.category));
      b.dataset.command=item.name;
      b.dataset.source=source;
      b.title=[engineLabel(source),item.category,item.brief,!item.runnable&&item.reason].filter(Boolean).join(" · ");
      b.setAttribute("aria-current",String(item.name===selected));
      list.append(b);
    }
    if(engine==="workflow"&&pipeline.visible()){
      if(!matches.length)list.append(node("p","没有匹配的内置流程。","muted"));
      return;
    }
    if(!matches.length){
      const readOnly=filtered.length>0;
      list.append(node("p",readOnly?"匹配的命令目前仅供查阅。":"没有匹配的命令。","muted"),
        button(readOnly?"查看命令说明":"清空筛选",()=>{
          if(!readOnly)el("search").value=el("category").value="";
          el("runnable").checked=false;
          filterList();el(readOnly?"runnable":"search").focus();
        }));
      clearDetail();
    }else if(!matches.some(i=>i.name===selected)||matches[0].name===q&&q!==selected){
      select(matches[0].name);
    }else if(!definition&&!el("detail").textContent){
      select(selected);
    }
  }
  function openCrater(name,params,notice){
    resetFilters();setEngine("custom");selected=name;
    filterList();tab(false);select(name,params,notice);
    el("list").querySelector("[aria-current=true]")?.scrollIntoView({block:"nearest"});
  }
  function reuseIssue(info,params,run){
    if(run&&!info.argv_prefix.every((v,i)=>run.argv?.[i]===v))
      return "同名命令的程序或解释器与该次运行不一致，未套用历史参数。请核对「运行程序与环境」。";
    if(run?.command_schema&&info.command_schema&&run.command_schema!==info.command_schema)
      return "该次运行后程序定义已变更，未套用历史参数。请按当前定义核对选项。";
    for(const [key,value] of Object.entries(params||{})){
      const p=info.parameters.find(item=>item.name===key);
      if(!p||!!p.multiple!==Array.isArray(value)||p.options?.length&&!p.options.includes(value))
        return "参数 "+key+" 与当前定义不匹配，未载入原参数。请重新核对。";
      if(p.mode==="input"&&[].concat(value).some(id=>!byId.has(id)))
        return "原参数 "+key+" 中有影像已移除，未载入原参数。请重新选择。";
    }
    return "";
  }
  async function select(name,initial=null,notice="",run=null){
    const owner=generation;
    clearDetail();message();selected=name;
    const ticket=detailTicket;
    for(const b of el("list").children)b.setAttribute("aria-current",String(b.dataset.command===name));
    el("detail").textContent="正在读取 "+name+" 的命令说明…";
    el("right").scrollTop=0;
    try{
      const info=await request("detail/"+encodeURIComponent(name));
      if(!live(owner)||ticket!==detailTicket)return;
      definition=info;
      const head=line(),root=el("detail");
      const source=engineOf(info),sourceLabel=engineLabel(source);
      head.append(node("h2",info.name),node("span",sourceLabel,"cmd-tag"));
      if(info.category&&info.category!==sourceLabel&&!info.spec)head.append(node("span",info.category,"cmd-tag"));
      head.append(node("span",info.runnable?"可运行":"仅查阅","cmd-tag"+(info.runnable?" available":"")));
      const nav=info.panel&&[...document.querySelectorAll("[data-section]")].find(b=>b.dataset.section===info.panel);
      if(nav&&info.runnable)head.append(node("span",undefined,"spacer"),button("前往"+nav.textContent.trim(),()=>nav.click()));
      if(source==="custom")custom.actions(head,info);
      if(info.runnable){
        const add=button("加入流程",()=>{
          if(webEnabled())return message("自定义流程使用本地 SPICE。请先关闭 WEB 再加入流程，或直接运行本次在线命令。",true);
          if(!pipeline.canAppend())return;
          const params=readParams(false,true);
          resetFilters();setEngine("workflow");
          pipeline.append(info,params);
          filterList();
        });
        add.id="cmd-add-step";
        add.title=pipeline.appendHint();
        head.append(add);
      }
      root.replaceChildren(head);
      if(info.title&&info.title!==info.name)root.append(node("h3",info.title));
      if(info.brief&&info.brief!==info.title)root.append(node("p",info.brief));
      if(source==="custom"&&info.argv_prefix?.length){
        const call=fold("运行程序与环境");call.className="cmd-help";
        call.append(node("pre",formatArgs(info.argv_prefix)));
        if(info.prefix)call.append(node("p","环境目录 · "+info.prefix));
        root.append(call);
      }
      const more=info.description&&info.description!==info.brief;
      if(more||info.examples?.length){
        const d=fold(info.examples?.length?"说明与示例":"详细说明");d.className="cmd-help";
        if(more)d.append(node("p",info.description));
        for(const example of info.examples||[])d.append(node("pre",example));
        root.append(d);
      }
      if(!info.runnable){
        const note=node("div",info.reason||"此命令暂不可直接运行。","cmd-unavailable");
        if(info.name==="gdal_mosaic")note.append(node("br"),button("使用已有正射镶嵌",()=>window.productionUI.mosaicMode()));
        else if(nav)note.append(node("br"),button("前往"+nav.textContent.trim(),()=>nav.click()));
        if(source==="workflow"){
          const edit=button("打开自定义流程编辑器",()=>{
            resetFilters();setEngine("workflow");
            pipeline.resumeCurrent({allowBlank:true});
            filterList();
          });
          edit.id="cmd-edit-pipeline";
          note.append(node("p","这里展示内置功能的说明。要查看、调整或移除自己添加的步骤，请打开自定义流程。"),edit);
        }
        if(["yolo_crater","matchcrater"].includes(info.name))note.append(node("br"),button("配置扩展组件",()=>window.setupUI.open("extensions")));
        root.append(note);
      }
      el("form").hidden=!info.parameters.length&&!info.runnable;
      el("actions").hidden=!info.runnable;
      el("tools").querySelector("h3").textContent=info.runnable?"参数设置":"参数说明";
      el("restore").hidden=el("presets").hidden=el("defaults").hidden=!info.runnable;
      const suggested=info.parameters.some(p=>p.preset!=null&&p.preset!=="");
      el("defaults").textContent="带 * 的参数必填。输出写入独立目录。"+
        (suggested?"留空时优先使用建议值，其余可选项沿用工具默认值。":"可选参数留空时沿用工具默认值。");
      if(notice){
        // 跨命令带入影像与检测记录，其他字段使用目标命令自己的建议值。
        const defaults=Object.fromEntries(info.parameters.filter(p=>suggestedValue(p)).map(p=>[p.name,p.preset]));
        initial={...defaults,...initial};
      }
      const saved=info.spec&&customDrafts.get(name);
      let issue=info.spec&&initial?reuseIssue(info,initial,run):"";
      if(issue)initial=null;
      let restored=null;
      if(!initial&&saved){
        const mismatch=saved.key!==customKey(info)?"程序或参数定义已更改，未载入原参数。请按当前定义重新填写。":
          reuseIssue(info,saved.params);
        if(mismatch){customDrafts.delete(name);issue=issue||mismatch;}
        else restored=saved.params;
      }
      const fields=initial||restored||(draft?.name===name?draft.params:null);
      const resetWeb=fields?.WEB&&info.parameters.some(p=>p.name==="WEB"&&p.single_command_only)&&/^(yes|true|1)$/i.test(fields.WEB);
      drawFields(resetWeb?{...fields,WEB:""}:fields);draft=null;
      if(issue)message(issue,true);
      else if(resetWeb)message("已恢复其他参数。需要联网初始化时，请重新开启 WEB。");
      else if(initial)message(notice||"已载入该次运行的参数。请重新核对输入文件与命令预览。");
      else if(restored)message("已恢复本任务中 "+name+" 的参数，运行前请重新预览。");
      if(notice&&info.runnable){
        el("message").dataset.handoff="1";
        const field=el("param-DETECTIONS")||el("param-IMAGES");
        field?.closest(".cmd-group")?.scrollIntoView({block:"start"});
        if(detectionSource()?.limitExceeded)choose(controls.get("IMAGES"));
      }
    }catch(error){if(live(owner)&&ticket===detailTicket){el("detail").replaceChildren();report(error);}}
  }

  const suggestedValue = p => definition?.spec?custom.displayValue(p.type,p.preset):p.preset!=null?String(p.preset):"";
  const suffixes = p => (p.suffixes||[]).map(s=>s.startsWith(".")?s:"."+s);
  function parameterDocs(p){
    const limits=[];
    if(p.flag&&p.flag!==p.name)limits.push("命令行选项 "+p.flag);
    if(p.count&&["integers","doubles"].includes(p.type))limits.push("填写 "+p.count+" 个数，用空格分隔");
    if(p.multiple&&p.min_items)limits.push("最少选择 "+p.min_items+" 个文件");
    if(p.multiple&&p.max_items)limits.push("最多选择 "+p.max_items+" 个文件");
    if(p.mode==="output"&&p.prefix)limits.push("前缀不带目录或扩展名，最多 64 个字符。程序会自动追加成果后缀。");
    if(p.suffixes?.length)limits.push("文件扩展名 "+suffixes(p).join("、"));
    if(p.minimum!=null)limits.push((p.minimum_inclusive===false?"> ": "≥ ")+p.minimum);
    if(p.maximum!=null)limits.push((p.maximum_inclusive===false?"< ": "≤ ")+p.maximum);
    if(p.odd)limits.push("仅奇数");
    if(p.filter)limits.push("文件类型 "+p.filter);
    if(p.pixel_type)limits.push("像元类型 "+p.pixel_type);
    if(p.inclusions?.length)limits.push("关联参数 "+p.inclusions.join("、"));
    if(p.exclusions?.length)limits.push("互斥参数 "+p.exclusions.join("、"));
    for(const [sign,others] of Object.entries(p.comparisons||{})){
      for(const other of others)limits.push(p.name+" "+sign+" "+other);
    }
    if(p.default!=null&&p.default!=="")limits.push("工具默认值 "+p.default);
    if(suggestedValue(p))limits.push("工作台建议值 "+p.preset);
    if(p.internal_default)limits.push("自动取值 "+p.internal_default);
    if(p.description&&p.description!==p.brief)limits.push(p.description);
    const details=p.mode==="run"?[]:p.option_details||[];
    if(!limits.length&&!details.length)return null;
    const d=fold("参数说明");
    for(const text of limits)d.append(node("p",text));
    for(const o of details){
      const entry=node("div",undefined,"cmd-option");entry.append(node("strong",o.value));
      for(const text of new Set([o.brief,o.description]))if(text)entry.append(node("p",text));
      if(o.inclusions?.length)entry.append(node("p","还需填写 "+o.inclusions.join("、")));
      if(o.exclusions?.length)entry.append(node("p","不能同时填写 "+o.exclusions.join("、")));
      d.append(entry);
    }
    return d;
  }
  window.commandParameterDocs=parameterDocs;
  function updateExpand(){
    const visible=groups.filter(g=>!g.box.hidden);
    el("expand").hidden=!visible.length;
    el("expand").textContent=visible.every(g=>g.box.open)?"收起全部":"展开全部";
  }
  function filterParameters(){
    const words=el("param-search").value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let total=0;
    for(const group of groups){
      let hits=0;
      for(const row of group.rows){
        row.field.hidden=!words.every(w=>row.text.includes(w));
        if(!row.field.hidden)hits++;
      }
      group.count.textContent=words.length?hits+" / "+group.rows.length:group.rows.length;
      group.box.hidden=!hits;
      if(words.length&&hits)group.box.open=true;
      else if(group.filtering)group.box.open=group.wasOpen;
      group.filtering=!!words.length;
      total+=hits;
    }
    el("param-count").textContent=total+" / "+controls.size+" 项";
    el("param-empty").hidden=total>0||!controls.size;
    updateExpand();
  }
  function reveal(input){
    if(!input)return;
    if(input.closest("[hidden]")){
      el("param-search").value="";filterParameters();
    }
    const box=input.closest(".cmd-group");
    if(box)box.open=true;
  }
  el("param-search").oninput=()=>{
    for(const group of groups)if(!group.filtering)group.wasOpen=group.box.open;
    filterParameters();
  };
  el("param-search").onkeydown=event=>{
    if(event.key==="Enter")event.preventDefault();
  };
  el("param-clear").onclick=()=>{el("param-search").value="";filterParameters();el("param-search").focus();};
  el("expand").onclick=()=>{
    const visible=groups.filter(g=>!g.box.hidden),open=visible.some(g=>!g.box.open);
    for(const g of visible)g.box.open=open;
    updateExpand();
  };
  el("form").addEventListener("invalid",event=>reveal(event.target),true);

  function detectionChoices(p,value){
    const input=node("div",undefined,"cmd-detections"),list=node("div",undefined,"cmd-detection-list");
    const note=node("div",undefined,"muted"),actions=line(),ids=Array.isArray(value)?[...value]:value?[value]:[];
    input.setAttribute("role","group");input.setAttribute("aria-label","选择 YOLO 检测记录");
    const options=new Map((p.option_details||[]).map(o=>[o.value,o]));
    const photos=()=>controls.get("IMAGES");
    const source={p,input,ids,issue:"",coverage:new Map()};
    const availableIds=()=>[...source.coverage.keys()].filter(id=>byId.has(id));
    const setImages=()=>{
      const images=photos();
      const available=availableIds();
      if(available.length>images.p.max_items){choose(images);return;}
      // 先保留用户调整过的左右顺序，再按批次补入新影像。
      const kept=images.ids.filter(id=>byId.has(id)&&source.coverage.has(id));
      images.ids.splice(0,images.ids.length,...new Set([...kept,...available]));
      images.render();invalidate();
    };
    const fill=button("带入影像",setImages);
    const clear=button("清除记录",()=>{
      ids.length=0;
      for(const box of list.querySelectorAll("input"))box.checked=false;
      invalidate();
    });
    actions.append(fill,clear);
    if(items.some(i=>i.name==="yolo_crater"&&i.runnable)){
      actions.append(button("去检测",()=>openCrater("yolo_crater",{IMAGES:[...photos().ids]},
        "请核对正射影像及检测参数。检测完成后可在运行记录中转入匹配。")));
    }
    for(const key of new Set([...ids,...options.keys()])){
      const opt=options.get(key),box=node("input"),entry=node("label"),description=node("span");
      box.type="checkbox";box.checked=ids.includes(key);box.value=key;
      const names=(opt?.images||[]).map(id=>byId.has(id)?fileName(byId.get(id)):"已移除");
      description.append(node("span",opt?.brief||"原检测记录不可用，请取消勾选"));
      if(names.length){
        const text=names.slice(0,3).join("、")+(names.length>3?" 等 "+names.length+" 景":"");
        description.append(node("small",text,"muted"));entry.title=names.join("\n");
      }
      box.onchange=()=>{
        const selectedIds=photos().ids;
        const auto=!selectedIds.length||(selectedIds.length===availableIds().length&&
          selectedIds.every(id=>source.coverage.has(id)));
        if(box.checked)ids.push(key);else ids.splice(ids.indexOf(key),1);
        invalidate();
        if(auto&&ids.length&&!source.limitExceeded)setImages();
      };
      entry.append(box,description);list.append(entry);
    }
    list.hidden=!list.children.length;
    input.append(list,note,actions);
    source.sync=()=>{
      const dir=controls.get("CSV_DIR")?.input;
      if(!dir||!photos())return;
      const images=photos().ids,disabled=!definition.runnable;
      const usingDir=!!dir.value;
      dir.disabled=disabled||!!ids.length;
      dir.placeholder=ids.length?"清除检测记录后可指定目录":"留空自动查找，或指定本机目录";
      const browse=dir.parentNode.querySelector("button");
      if(browse)browse.disabled=dir.disabled;
      for(const box of list.querySelectorAll("input"))box.disabled=disabled||usingDir&&!box.checked;
      const counts=source.coverage;counts.clear();
      for(const key of ids)for(const id of options.get(key)?.images||[])counts.set(id,(counts.get(id)||0)+1);
      const available=availableIds().length;
      source.limitExceeded=available>photos().p.max_items;
      fill.textContent=source.limitExceeded?"选择部分影像":"带入影像";
      clear.hidden=fill.hidden=!ids.length;
      clear.disabled=disabled;fill.disabled=disabled||!available;
      source.issue=!ids.length?"":ids.some(id=>!options.has(id))?"原检测记录不可用，请取消勾选。":
        !available?"所选批次的原图已从本任务移除，请先恢复本地输入或改选批次。":
        ids.length>12?"最多合并 12 批检测记录，请取消多余的批次。":
        images.some(id=>!counts.has(id))?"有影像缺少检测记录，请补选批次或移除影像。":
        images.some(id=>counts.get(id)>1)?"有影像对应多份检测表，请取消重复批次或移除重复影像。":
        !images.length?"请在 IMAGES 中选择 2–12 景已检测影像。":
        images.length<2?"请再选一景有检测结果的影像，可合并多个检测批次。":"";
      note.classList.toggle("error",!!source.issue);
      note.textContent=source.issue||(ids.length?"已选 "+ids.length+" 批，覆盖 "+available+" 景。"+
        (available<counts.size?"另有 "+(counts.size-available)+" 景已从本任务移除。":"")+"按所选影像的顺序匹配。":
        usingDir?"使用指定目录。清空 CSV_DIR 后可选择检测记录。":
        list.hidden?"本任务暂无检测记录，可先运行 YOLO 或使用本机检测表。":
        "可合并多个检测批次。留空使用本机检测表。");
    };
    return source;
  }

  function drawFields(values=null){
    controls.clear();el("fields").replaceChildren();invalidate();
    el("param-search").value="";
    const byGroup=new Map();
    for(const p of definition.parameters){
      const name=p.name, group=p.group||"通用参数";
      if(!byGroup.has(group)){
        const box=fold(group),count=node("span",undefined,"cmd-group-count");
        box.className="cmd-group";box.querySelector("summary").append(count);
        box.ontoggle=updateExpand;
        const blocked=engineOf(definition)==="ASP"&&p.blocked&&definition.parameters
          .filter(field=>field.group===group).every(field=>field.blocked===p.blocked);
        if(blocked)box.append(node("p",p.blocked,"muted cmd-group-note"));
        byGroup.set(group,{box,count,blocked,rows:[]});el("fields").append(box);
      }
      const section=byGroup.get(group);
      const field=node("div",undefined,"cmd-field");
      const reference=engineOf(definition)==="ASP"&&p.blocked;
      if(reference)field.classList.add("cmd-reference");
      const label=node("label"),heading=node("span",name,"cmd-label");
      const kind=p.mode==="file"?"配套文件":p.mode==="directory"?"本机目录":
        p.mode==="run"?"本任务成果":p.mode==="input"?(p.multiple?"输入列表":"输入文件"):
        p.mode==="output"?(p.prefix?"输出前缀":"输出文件名"):typeNames[p.type]||p.type;
      if(p.required)heading.append(node("span","*","cmd-required"));
      if(!reference)heading.append(node("small",kind));
      label.append(heading);
      if(p.suffixes?.length)heading.append(node("small",suffixes(p).join(" / ")));
      if(p.flag&&p.flag!==name)label.append(node("code",p.flag,"cmd-flag"));
      if(p.brief)label.append(node("span",p.brief,"muted"));
      if(p.single_command_only)label.append(node("p","执行时向 ISIS 服务发送影像标签，将相机表写入副本。仅本次命令有效，不下载整套核文件。","muted"));
      if(suggestedValue(p))label.append(node("span","建议值 "+p.preset,"cmd-suggested"));
      if(p.blocked&&!section.blocked)label.append(node("p",p.blocked,reference?"muted":"error"));
      const id="cmd-param-"+name.replace(/[^A-Za-z0-9_-]/g,"_");label.htmlFor=id;field.append(label);
      const noRuns=p.mode==="run"&&!p.options?.length;
      const disabled=!!p.blocked||!definition.runnable||noRuns;
      let value=values?values[name]??"":suggestedValue(p);
      if(definition.spec&&p.mode==="value")value=custom.displayValue(p.type,value);
      let input;
      if(definition.name==="matchcrater"&&name==="DETECTIONS"){
        const source=detectionChoices(p,value);
        input=source.input;
        field.append(input);controls.set(name,source);
      }else if(p.mode==="input"){
        const block=node("div",undefined,"cmd-file"),row=line(),list=node("ol");
        const ids=(Array.isArray(value)?value:[value]).filter(id=>byId.has(id));
        const control={p,ids,render(){
          input.textContent=!ids.length?"选择任务输入":p.multiple?"已选 "+ids.length+" 个文件":fileName(byId.get(ids[0]));
          input.title=ids.map(id=>byId.get(id).path).join("\n");
          clear.hidden=!ids.length;
          list.replaceChildren();list.hidden=!p.multiple||!ids.length;
          if(!list.hidden)ids.forEach((id,index)=>{
            const li=node("li"),r=line(),entry=node("span",fileName(byId.get(id)));
            entry.title=byId.get(id).path;
            const up=button("上移",()=>{ids.splice(index-1,0,...ids.splice(index,1));control.render();invalidate();});
            up.disabled=!index;
            r.append(entry,up,button("移除",()=>{ids.splice(index,1);control.render();invalidate();}));
            li.append(r);list.append(li);
          });
        }};
        input=button("",()=>choose(control));
        const clear=button("清除",()=>{ids.length=0;control.render();invalidate();});
        row.append(input,clear);block.append(row,list);field.append(block);
        controls.set(name,control);control.render();
      }else{
        const options=p.options?.length?p.options:p.type==="boolean"?["true","false"]:[];
        const hasDefault=p.default!=null&&p.default!=="";
        const fallback=suggestedValue(p)?"建议 · "+p.preset:hasDefault?"默认 · "+p.default:p.internal_default||(!p.required?"自动 / 未设置":"请选择");
        const names=new Map((p.option_details||[]).map(o=>[o.value,o.brief]));
        if(p.mode==="run"){
          input=node("select");
          input.append(option("",noRuns?p.empty_note||"暂无可用平差，请先运行 bundle_adjust":p.placeholder||"不使用平差修正"));
          for(const v of options)input.append(option(v,names.get(v)||v));
          if(value&&!options.includes(value))label.append(node("p","原运行记录不可用，请重新选择。","error"));
        }else if(options.length){
          input=node("select");input.append(option("",p.single_command_only?"默认 · 本地（WEB=no）":fallback));
          for(const v of options){
            const text=p.single_command_only?(v==="true"?"开启 · 在线初始化（WEB=yes）":"关闭 · 本地初始化（WEB=no）"):
              p.type==="boolean"?(String(v).toLowerCase()==="true"?"是":"否")+" · "+v:
              ["ASP","custom"].includes(engineOf(definition))&&names.get(v)?v+" · "+names.get(v):v;
            input.append(option(v,text));
          }
        }else{
          input=node("input");
          if(["integer","double","float","real"].includes(p.type)){
            input.type="number";input.step=p.type==="integer"?"1":"any";
            if(p.minimum!=null)input.min=p.minimum;
            if(p.maximum!=null)input.max=p.maximum;
          }
          input.placeholder=p.placeholder||(p.required?"填写 "+name:fallback);
          if(["integers","doubles"].includes(p.type)){
            const hint=p.count+" 个数，用空格分隔";
            input.title=hint;
            if(!p.placeholder)input.placeholder=hint;
          }
          if(p.mode==="output"){
            const example=p.prefix?"例如 result":"例如 result"+(suffixes(p)[0]||(engineOf(definition)==="ISIS"?".cub":""));
            input.maxLength=p.prefix?64:128;input.placeholder=p.placeholder||(p.required?example:fallback);
            input.title=p.prefix?"只填前缀，以英文字母或数字开头，可含短横线和下划线":
              "只填文件名，以英文字母或数字开头，可含点、短横线和下划线";
          }
        }
        input.value=disabled||p.mode==="run"&&!options.includes(value)?"":value;
        input.required=!!p.required&&!suggestedValue(p);
        input.oninput=input.onchange=invalidate;
        if(p.mode==="file"||p.mode==="directory"){
          const directory=p.mode==="directory";
          input.dataset.localPath="true";
          input.placeholder=p.placeholder||(directory?"留空自动查找，或指定本机目录":"输入本机配套文件绝对路径");
          const box=line(),target=el(directory?"custom-directory":"custom-aux");
          const chooser=window.webkit?.messageHandlers?.chooseDirectory;
          box.append(input);
          if(chooser){
            const browse=button(directory?"选择目录":"选择文件",event=>{
              if(!event.isTrusted)return;
              target.oninput=()=>{
                if(!input.isConnected)return;
                input.value=target.value;target.value="";target.oninput=null;invalidate();
              };
              chooser.postMessage(target.id);
            });
            browse.disabled=disabled;box.append(browse);
          }
          field.append(box);
        }else field.append(input);
        controls.set(name,{p,input});
      }
      input.id=id;input.disabled=disabled;input.dataset.param=name;
      const docs=parameterDocs(p);if(docs)field.append(docs);
      section.rows.push({field,p,text:[name,p.flag,p.brief,p.description,p.group,p.options?.join(" "),kind,
        ...(p.option_details||[]).map(o=>o.brief)].join(" ").toLowerCase()});
      section.box.append(field);
    }
    groups=[...byGroup.values()];
    const small=definition.parameters.filter(p=>!p.blocked).length<=12;
    groups.forEach(({box,rows},index)=>{
      box.open=index===0||rows.some(({p})=>!p.blocked&&(small||p.single_command_only||p.required||["input","output","run"].includes(p.mode)));
    });
    el("param-tools").hidden=!controls.size;
    filterParameters();
    detectionSource()?.sync();updateActions();
    if(!controls.size)el("fields").append(node("p","此命令无需填写参数。","muted"));
  }
  function readParams(onlyValues=false,partial=false){
    const params=Object.create(null);
    for(const {p,input,ids} of controls.values()){
      if(p.blocked||onlyValues&&(p.mode!=="value"||p.single_command_only))continue;
      if(ids){
        if(ids.length)params[p.name]=p.multiple?[...ids]:ids[0];
        else if(p.required&&!partial){
          const input=el("param-"+p.name);
          reveal(input);input.focus();throw Error("请为 "+p.name+" 选择任务输入。");
        }
      }else{
        const value=p.mode==="file"||p.mode==="directory"?input.value:input.value.trim();
        if(value)params[p.name]=value;
      }
    }
    return params;
  }

  function choose(control){
    custom.cancelImport();
    picker=control;checked=new Set(control.ids);chooserPage=0;
    const kinds=suffixes(control.p);
    el("picker-title").textContent=control.p.name+" · "+(control.p.multiple?"按勾选顺序加入文件":"选择任务输入")+
      (kinds.length?" · "+kinds.join(" / "):"");
    el("picker-search").value="";el("picked-only").checked=false;
    renderChoices();el("picker").showModal();el("picker-search").focus();
  }
  function renderChoices(){
    const q=el("picker-search").value.toLocaleLowerCase(),limit=50;
    const kinds=suffixes(picker.p).map(s=>s.toLowerCase());
    const detection=picker.p.name==="IMAGES"?detectionSource():null;
    const eligible=inputs.filter(f=>(!detection?.ids.length||detection.coverage.has(f.id)||checked.has(f.id))&&
      (!el("picked-only").checked||f.selected)&&
      (!kinds.length||kinds.some(ext=>f.path.toLowerCase().endsWith(ext))));
    const matches=eligible.filter(f=>f.path.toLocaleLowerCase().includes(q));
    const set=ids=>{checked=new Set(ids);chooserPage=0;renderChoices();};
    for(const id of ["picker-all","picker-clear","picker-conditions"])el(id).hidden=!picker.p.multiple;
    el("picker-all").disabled=!matches.length;
    el("picker-all").onclick=()=>{
      try{set(window.imagePicker.combine(checked,matches.map(f=>f.id),"add",picker.p.max_items));}
      catch(e){el("picker-count").textContent=e.message;}
    };
    el("picker-clear").onclick=()=>set([]);
    el("picker-conditions").onclick=()=>{
      const source=inputs,control=picker;
      window.imagePicker.inputs({title:"按条件选择命令输入",items:eligible,query:el("picker-search").value,
        chosen:checked,max:picker.p.max_items,valid:()=>picker===control&&source===inputs&&el("picker").open,change:set});
    };
    const list=el("picker-list");list.replaceChildren();
    const update=()=>{
      const max=picker.p.max_items;
      el("picker-count").textContent=(detection?.ids.length?"仅显示所选批次与已选影像 · ":"")+
        matches.length+" 个文件 · 已选 "+checked.size+(max?" / "+max:"")+" 个 · 第 "+(chooserPage+1)+" / "+Math.max(1,Math.ceil(matches.length/limit))+" 页";
      el("picker-apply").disabled=!checked.size||!!max&&checked.size>max;
    };
    if(!matches.length)list.append(node("p",inputs.length?"没有匹配的文件。"+(kinds.length?"此参数支持 "+kinds.join("、")+"。":""):
      "请先在「本地输入」登记文件，返回命令库后刷新。","muted"));
    for(const file of matches.slice(chooserPage*limit,(chooserPage+1)*limit)){
      const label=node("label"),check=node("input");
      check.type=picker.p.multiple?"checkbox":"radio";check.name="cmd-input-file";check.checked=checked.has(file.id);
      check.onchange=()=>{
        if(!picker.p.multiple)checked.clear();
        if(check.checked)checked.add(file.id);else checked.delete(file.id);
        update();
      };
      label.append(check,node("span",file.path),node("small",humanBytes(file.size)));
      if(file.selected)label.append(node("span","任务已选","cmd-tag"));
      list.append(label);
    }
    el("picker-prev").disabled=!chooserPage;
    el("picker-next").disabled=(chooserPage+1)*limit>=matches.length;
    list.scrollTop=0;update();
  }
  el("picker-prev").onclick=()=>{chooserPage--;renderChoices();};
  el("picker-next").onclick=()=>{chooserPage++;renderChoices();};
  el("picker-search").oninput=el("picked-only").onchange=()=>{chooserPage=0;renderChoices();};
  el("picker-close").onclick=()=>el("picker").close();
  el("picker-apply").onclick=()=>{
    picker.ids.splice(0,picker.ids.length,...checked);picker.render();invalidate();el("picker").close();
  };

  // 预设仅包含非文件参数。应用前根据当前环境的定义过滤并校验。
  const definitionGuard=()=>definition?.definition_revision?{expected_revision:definition.definition_revision}:{};
  function checkPreset(item){
    if(item?.name!==selected||!item.params||typeof item.params!=="object"||Array.isArray(item.params))
      throw Error("预设与当前命令不匹配。");
    const params=Object.create(null);
    for(const [key,raw] of Object.entries(item.params)){
      const entry=controls.get(key);
      if(entry?.p.mode!=="value"||entry.p.blocked||entry.p.single_command_only||typeof raw!=="string")
        throw Error("预设中含有无法复用的参数 "+key);
      const value=definition?.spec?custom.displayValue(entry.p.type,raw):raw;
      if(!value.trim())continue;
      const test=entry.input.cloneNode(true);test.value=value;
      if(test.value!==value||value&&!test.checkValidity())throw Error("请核对 "+key+" 的取值。");
      params[key]=value;
    }
    if(!Object.keys(params).length)throw Error("预设中没有参数值。请先填写至少一项非文件参数。");
    return params;
  }
  let presetLoad;
  function presetAction(fn){
    return async()=>{
      const owner=generation,ticket=detailTicket,load=presetLoad;
      const valid=()=>live(owner)&&ticket===detailTicket&&load===presetLoad&&el("preset-dialog").open;
      el("preset-error").textContent="";
      try{await fn(valid);}
      catch(error){if(valid())el("preset-error").textContent=error.message;}
    };
  }
  function drawPresets(){
    const list=el("preset-list");list.replaceChildren();
    for(const item of sets.filter(s=>s.name===selected)){
      const row=line(),title=node("strong",item.title);
      title.title=Object.entries(item.params).map(([k,v])=>k+"="+v).join("\n");
      row.append(title,button("应用",presetAction(()=>{
        const values=checkPreset(item);
        for(const [name,value] of Object.entries(values))controls.get(name).input.value=value;
        invalidate();el("preset-dialog").close();
        message(`已应用「${item.title}」的 ${Object.keys(values).length} 项参数，其余设置保留。请重新预览。`);
      })),button("导出",()=>{
        const url=URL.createObjectURL(new Blob([JSON.stringify(item,null,2)],{type:"application/json"}));
        const a=node("a");a.href=url;a.download="command-preset.json";a.click();setTimeout(()=>URL.revokeObjectURL(url),20000);
      }),button("删除",presetAction(async valid=>{
        if(!confirm("删除预设「"+item.title+"」？"))return;
        const result=await request("remove-preset",{name:selected,title:item.title,expected_params:item.params,...definitionGuard()});
        if(valid()){sets=result;drawPresets();}
      })));
      list.append(row);
    }
    if(!list.children.length)list.append(node("p","此命令还没有保存的预设。","muted"));
  }
  async function savePreset(title,params,valid,same){
    title=typeof title==="string"?title.trim():"";
    if(!title||title.length>48)throw Error("请输入 1–48 个字符的预设名称。");
    // 允许打开即保存，先等本次窗口的列表到达，避免未核对同名预设就覆盖。
    await presetLoad;
    if(!same())return;
    const seen=sets.find(s=>s.name===selected&&s.title===title);
    if(seen&&!confirm("覆盖已有预设「"+title+"」？"))return;
    const result=await request("presets",{name:selected,title,params,expected_params:seen?.params??null,...definitionGuard()});
    if(valid()){sets=result;if(same())el("preset-name").value="";drawPresets();}
  }
  el("presets").onclick=()=>{
    custom.cancelImport();
    el("preset-name").value=el("preset-file").value="";
    el("preset-file").onchange?.();
    el("preset-list").textContent="正在读取预设…";el("preset-dialog").showModal();
    presetLoad=request("presets");
    return presetAction(async valid=>{
      try{
        const result=await presetLoad;
        if(valid()){sets=result;drawPresets();}
      }catch(error){
        if(valid())el("preset-list").textContent="预设未加载，请关闭后重新打开。";
        throw error;
      }
    })();
  };
  el("preset-close").onclick=()=>el("preset-dialog").close();
  el("preset-file").addEventListener("change",()=>{el("preset-error").textContent="";});
  el("preset-name").oninput=()=>{el("preset-error").textContent="";};
  el("preset-save").onclick=presetAction(valid=>{
    const title=el("preset-name").value;
    return savePreset(title,checkPreset({name:selected,params:readParams(true)}),valid,()=>valid()&&title===el("preset-name").value);
  });
  el("preset-import").onclick=presetAction(async valid=>{
    const file=el("preset-file").files[0];
    if(!file||file.size>128*1024)throw Error("请选择 128 KiB 以内的 JSON 预设。");
    const title=el("preset-name").value;
    const same=()=>valid()&&file===el("preset-file").files[0]&&title===el("preset-name").value;
    let item;
    try{item=await readJsonFile(file);}
    catch(e){if(same())throw e;return;}
    if(!same())return;
    await savePreset(title||item?.title,checkPreset(item),valid,same);
  });

  async function submit(start){
    if(pending||!definition?.runnable||start&&!preview||!start&&el("preview").disabled)return;
    const owner=generation,ticket=detailTicket;
    let ready=false;
    pending=true;message();updateActions();
    try{
      const body={name:selected,params:readParams()};
      if(start&&JSON.stringify(body)!==preview.snapshot)throw Error("参数已变更，请重新预览。");
      const snapshot=JSON.stringify(body);
      const result=await request(start?"start":"preview",start?{...body,token:preview.token}:{...body,...definitionGuard()});
      if(!live(owner))return;
      if(start){
        if(ticket!==detailTicket){refreshHistory();return;}
        invalidate();
        showSubmitted(result);
      }else if(ticket===detailTicket&&snapshot===JSON.stringify({name:selected,params:readParams()})){
        preview={...result,snapshot};
        el("preview-summary").textContent=result.summary;el("argv").textContent=commandLines(result);
        el("preview-summary").hidden=el("argv").hidden=false;
        el("review").scrollTop=0;
        ready=true;
      }
    }catch(error){if(live(owner)&&ticket===detailTicket){invalidate();report(error);}}
    finally{
      if(live(owner)&&ticket===detailTicket){
        pending=false;updateActions();
        if(ready&&!showHistory&&!el("start").disabled)el("start").focus();
      }
    }
  }
  el("form").onsubmit=event=>{event.preventDefault();submit(false);};
  el("queue").onclick=()=>{
    try{
      const body={name:selected,params:readParams()};
      if(!preview||JSON.stringify(body)!==preview.snapshot)throw Error("请先按当前参数重新预览。");
      window.computeUI.add("command",{...body,token:preview.token});
    }catch(e){report(e);}
  };
  el("start").onclick=()=>submit(true);
  el("restore").onclick=()=>{drawFields();message();};

  async function runAction(run,action,name){
    if(name&&registering(run))return;
    const owner=generation,opened=taskTicket,origin=task,key=run.id+"/"+(name||action);
    if(importing.has(key))return;
    importing.add(key);drawHistory();message();
    try{
      const result=await request(encodeURIComponent(run.id)+"/"+action,name?{name}:{});
      // 登记过程中可以先去本地输入，刷新同一次打开的任务，不强制返回命令库。
      if(name&&opened===taskTicket&&origin===current?.id)await loadCatalog();
      if(!live(owner))return;
      message(result.message||(name?"已登记到本地输入。":"正在停止命令。"));
      if(name){
        const catalog=await request("");
        if(live(owner)){setInputs(catalog.inputs);pipeline.refreshAvailable();}
      }
      if(live(owner))await refreshHistory();
    }catch(error){
      if(live(owner)){
        report(error);
        if(name)await refreshHistory();
      }
    }
    finally{if(live(owner)){importing.delete(key);drawHistory();}}
  }
  let tableTicket=0;
  let imageRequest=null;
  const imageDialog=el("image-dialog"),image=el("image"),imageBox=el("image-content");
  function releaseImage(){
    imageRequest?.abort();imageRequest=null;
    if(image.src)URL.revokeObjectURL(image.src);
    image.removeAttribute("src");imageBox.hidden=true;
  }
  el("image-close").onclick=()=>imageDialog.close();
  imageDialog.onclose=releaseImage;
  el("image-scale").onclick=()=>{
    const full=imageBox.classList.toggle("actual");
    el("image-scale").textContent=full?"适应窗口":"原尺寸";
  };
  async function showDetection(run,file,record){
    releaseImage();
    const owner=generation,controller=imageRequest=new AbortController();
    const valid=()=>live(owner)&&imageDialog.open&&controller===imageRequest;
    el("image-title").textContent=record.name+" · 检测标注";
    const note=el("image-note");
    note.className="muted";note.textContent="正在读取标注图…";
    imageBox.classList.remove("actual");el("image-scale").disabled=true;
    el("image-scale").textContent="原尺寸";imageDialog.showModal();
    try{
      const url="/api/"+path(encodeURIComponent(run.id)+"/image/"+encodeURIComponent(file.name));
      const response=await fetch(url,{signal:controller.signal,
        headers:{Authorization:"Bearer "+sessionStorage.getItem("workbench-token")}});
      if(!response.ok)throw Error((await response.json()).error||"读取标注图失败");
      const blob=await response.blob();
      if(!valid())return;
      image.src=URL.createObjectURL(blob);await image.decode();
      if(!valid())return;
      imageBox.hidden=false;imageBox.scrollTop=imageBox.scrollLeft=0;
      el("image-scale").disabled=false;
      note.textContent=record.count+" 个候选坑 · 标注图 "+image.naturalWidth+" × "+image.naturalHeight+" 像素 · 坑位坐标请查看检测表。";
    }catch(error){if(valid()){note.className="error";note.textContent=error.message||"标注图无法显示";}}
  }
  el("table-close").onclick=()=>el("table-dialog").close();
  async function showTable(run,file){
    const owner=generation,ticket=++tableTicket,dialog=el("table-dialog");
    const note=el("table-note"),content=el("table-content");
    el("table-title").textContent=file.name;
    content.replaceChildren();content.hidden=true;
    note.className="muted";note.textContent="正在读取表格…";dialog.showModal();
    const valid=()=>live(owner)&&dialog.open&&ticket===tableTicket;
    try{
      const result=await request(encodeURIComponent(run.id)+"/table/"+encodeURIComponent(file.name));
      if(!valid())return;
      note.textContent=(result.truncated?"仅显示前 "+result.rows.length+" 行，完整文件请打开成果目录。":
        "共 "+result.rows.length+" 行。")+(run.name==="matchcrater"?" 匹配候选来自正射影像，需核实对应关系。":"");
      const table=node("table"),header=table.createTHead().insertRow(),body=table.createTBody();
      for(const text of result.headers)header.append(node("th",text));
      for(const cells of result.rows){
        const row=body.insertRow();
        for(const text of cells)row.insertCell().textContent=text;
      }
      content.append(table);content.hidden=false;content.scrollLeft=content.scrollTop=0;
    }catch(error){if(valid()){note.className="error";note.textContent=error.message||String(error);}}
  }
  function historyEntry(run){
    // 一条中断或残缺的运行记录不应阻塞其他成果，也不能据此还原可执行的流程。
    const outputs=run.outputs??[],calls=run.argvs??[],steps=run.recipe?.steps;
    if(Array.isArray(run.argv??[])&&Array.isArray(calls)&&calls.every(Array.isArray)&&
       Array.isArray(outputs)&&outputs.every(file=>typeof file?.name==="string")&&
       (run.engine!=="pipeline"||(
         Array.isArray(steps)&&steps.every(step=>typeof step?.name==="string")&&
         Array.isArray(run.input_names)&&Array.isArray(run.step_names)&&run.step_names.every(s=>typeof s==="string")&&
         Array.isArray(run.step_numbers??[])&&Array.isArray(run.requested_steps??[])&&
         Array.isArray(run.skipped??[])&&(run.skipped??[]).every(row=>row?.step_no!=null)&&
         outputs.every(file=>!file.step_no||steps[file.step_no-1]))))return run;
    return {id:run.id,name:run.name,status:"invalid",created_at:run.created_at,log:run.log,log_path:run.log_path,
      message:"运行记录不完整，无法核对成果。请查看日志。"};
  }
  function registered(run,file){
    return run.status==="succeeded"&&!run.directory_issue&&(!run.task_id||run.task_id===task)&&
      file.importable&&!file.issue&&file.registered===true&&typeof file.path==="string"&&!!file.path;
  }
  function locateOutput(owner,run,file){
    if(!live(owner)||!runs.includes(run)||!registered(run,file))return;
    window.workbenchView.show("input-panel");
    catalogConditions={};
    $("catalog-search").value=file.path;
    $("catalog-search-form").requestSubmit();
  }
  // 只刷新可选文件，不把后台产物追加到用户已经配置好的命令或流程中。
  async function syncRegisteredInputs(){
    if(el("browser").inert)return;
    const added=runs.some(run=>run.outputs?.some(file=>registered(run,file)&&file.product_id&&!byId.has(file.product_id)));
    const removed=new Set(runs.flatMap(run=>(run.outputs||[]).filter(file=>file.removed).map(file=>file.path)));
    const changed=added||removed.size>0&&inputs.some(item=>removed.has(item.path));
    // 从计算队列直接打开时，命令列表可能已是最新的，但本地输入页仍停留在提交前。
    const stale=runs.some(run=>run.outputs?.some(file=>registered(run,file)))&&catalogPage?.total!==inputs.length;
    if(!changed&&!stale)return;
    const owner=generation,ticket=historyTicket,before=inputs;
    const valid=()=>live(owner)&&ticket===historyTicket&&before===inputs;
    loadCatalog({notifyProduction:false}).catch(error=>{
      if(live(owner)&&ticket===historyTicket)message("本地输入列表刷新失败。"+error.message,true);
    });
    if(!changed)return;
    try{
      const catalog=await request("");
      if(!valid())return;
      setInputs(catalog.inputs);
      pipeline.refreshAvailable();
      if(el("picker").open&&picker)renderChoices();
    }catch(error){
      if(live(owner)&&ticket===historyTicket)message("命令输入列表刷新失败，请刷新后再选。"+error.message,true);
    }
  }
  function drawHistory(){
    const container=el("history"),owner=generation;
    const expanded=new Set([...container.querySelectorAll("details[open]")].map(d=>d.dataset.key));
    const scroll=container.scrollTop,contents=[];
    if(!runs.length)contents.push(node("p","本任务尚未运行命令。可在「浏览与调参」中选择命令并预览。","muted"));
    for(const run of runs){
      const card=node("article"),head=line();
      card.dataset.run=run.id;
      const item=items.find(i=>i.name===run.name);
      head.append(node("h3",run.name));
      if(item||run.engine)head.append(node("span",engineLabel(run.engine||engineOf(item)),"cmd-tag"));
      const files=run.outputs||[],changed=files.filter(file=>file.issue).length;
      const warning=run.directory_issue?"成果目录不可用":changed?changed+" 个成果需核对":"";
      head.append(node("span",warning||(run.cancelling?"正在停止":states[run.status]||run.status),
        "cmd-tag "+(warning?"needs-review":run.status)),
        node("time",new Date(run.created_at).toLocaleString("zh-CN"),"muted"),node("span",undefined,"spacer"));
      const flow=run.engine==="pipeline";
      const open=button(flow?"复用流程":"复用参数",()=>{
        if(flow){
          resetFilters();setEngine("workflow");
          pipeline.reuse(run);filterList();
          return;
        }
        resetFilters();
        selected=run.name;filterList();tab(false);select(run.name,run.params,"",run);
        el("list").querySelector("[aria-current=true]")?.scrollIntoView({block:"nearest"});
      });
      open.disabled=run.status==="invalid"||(flow?!run.recipe:!item?.runnable);head.append(open);
      const detector=run.name==="yolo_crater"&&run.status==="succeeded",images=run.params?.IMAGES;
      const detections=detector&&Array.isArray(images)&&run.params.OUTPUT&&Array.isArray(run.detections)&&
        images.length===run.detections.length&&images.every((id,i)=>typeof id==="string"&&id&&run.detections[i]?.id===id)
        ?run.detections:[];
      const tables=new Set(files.filter(file=>!file.issue).map(file=>file.name));
      const available=detections.filter(row=>!run.directory_issue&&(!run.outputs||tables.has(row.csv)));
      if(available.length){
        const next=button("用于撞击坑匹配",()=>{
          const ids=available.map(row=>row.id).filter(id=>byId.has(id));
          const notice=ids.length>12?"已选中本次 YOLO 检测，请从中选择 2–12 景进行匹配。":
            ids.length<2?"请再勾选其他批次，至少使用两景检测结果。":
            "已载入 "+ids.length+" 景原始正射影像及对应的 YOLO 检测表。请核对影像顺序与匹配参数。";
          openCrater("matchcrater",{IMAGES:ids.length>12?[]:ids,DETECTIONS:[run.id]},notice);
        },"primary");
        if(available.length!==detections.length)next.textContent+="（"+available.length+" 景可用）";
        next.disabled=!items.find(i=>i.name==="matchcrater")?.runnable;
        head.append(next);
      }
      if(run.status==="succeeded"&&run.outputs?.length&&!run.directory_issue&&window.webkit?.messageHandlers?.openResults){
        head.append(button("打开成果目录",event=>{
          if(event.isTrusted)window.webkit.messageHandlers.openResults.postMessage("commands/"+task+"/"+run.id);
        }));
      }
      if(active(run)){
        const cancel=button("停止",()=>runAction(run,"cancel"));
        cancel.disabled=run.cancelling||importing.has(run.id+"/cancel");head.append(cancel);
      }else if(flow&&run.plan_hash&&["failed","interrupted","cancelled","paused"].includes(run.status)){
        const resume=button(run.completed_steps?"从断点续跑":"重试流程",()=>runAction(run,"resume"),"primary");
        resume.disabled=importing.has(run.id+"/resume");
        resume.title="核验原始输入、科研环境和已完成的成果，损坏的步骤会重算。";
        head.append(resume);
      }
      card.append(head);
      if(detector&&!detections.length)card.append(node("p","检测记录与原图对应关系不完整，请重新检测后再匹配。","error"));
      else if(!run.directory_issue&&available.length!==detections.length)
        card.append(node("p","缺失或变化的检测表已排除，需重新检测对应影像。","error"));
      if(flow){
        const progress=node("progress");
        progress.max=run.step_count;
        progress.value=run.status==="succeeded"?run.step_count:(run.completed_steps??Math.max(0,run.step-1));
        progress.setAttribute("aria-label","流程已完成步骤");
        const names=fold("流程步骤 · "+run.step_count+" 步 · "+run.input_names.length+" 景");
        names.dataset.key=run.id+"-steps";names.open=expanded.has(names.dataset.key);
        names.append(node("p",run.input_names.join("、")));
        for(const [i,name] of run.step_names.entries()){
          const text=i<(run.reused_steps||0)?"断点复用":i<progress.value?
            (run.step_roles?.[i]==="reuse"?"已复用":"完成"):i+1===run.step?states[run.status]:"未执行";
          names.append(node("p",text+" · "+name));
        }
        if(active(run))card.append(progress);
        if(run.plan_hash&&run.status!=="succeeded"){
          card.append(node("p","已保存 "+progress.value+" / "+run.step_count+" 步 · 暂存 "+
            humanBytes(run.checkpoint_bytes||0)+" · 全部完成后统一发布。","muted"));
        }
        card.append(names);
      }
      if(run.message){
        const automatic=run.name==="matchcrater"&&run.status==="succeeded"&&!run.params?.OFFSET;
        const note=automatic?"。自动引导含随机步骤，重复匹配时数量可能变化。":"";
        card.append(node("p",(warning?"原运行记录 · ":"")+run.message+note,run.status==="failed"?"error":"muted"));
      }
      if(registering(run)){
        card.append(node("p","正在核对最终影像并登记到本地输入，原有勾选不变。","muted"));
      }else if(run.status==="succeeded"&&run.auto_register?.message){
        const changedLinks=!warning&&run.auto_register.added>files.filter(file=>registered(run,file)).length;
        const extra=changedLinks?"。当前关联已变化，如需恢复请手动登记。":"";
        card.append(node("p","运行结束时 · "+run.auto_register.message+extra,run.auto_register.failed?"warning":"muted"));
      }
      const details=fold("命令与日志");details.dataset.key=run.id;details.open=expanded.has(run.id);
      details.append(node("pre",commandLines(run)));
      if(run.log)details.append(node("pre",run.log));
      if(run.log_path)details.append(node("p","完整日志 · "+run.log_path,"muted"));
      card.append(details);
      if(run.directory_issue)card.append(node("p",run.directory_issue,"error"));
      for(const file of run.outputs||[]){
        const row=line();row.classList.add("cmd-output");
        const title=node("span",file.name);title.title=file.path;
        if(flow&&file.step_no){
          const steps=run.recipe.steps,inline=file.batch&&run.input_names.length>1;
          const batch=inline?"第 "+file.batch+" 景 · "+run.input_names[file.batch-1]+" · ":"";
          const final=run.requested_steps?run.requested_steps.includes(file.step_no-1):file.final_image||file.step_no===steps.length;
          const role=run.requested_steps?"所选步骤成果":file.step_no===steps.length?"末步成果":"分支最终影像";
          title.append(node("small",batch+"第 "+file.step_no+" 步 · "+steps[file.step_no-1].name+
            " · "+(final?role:"中间成果"),final?"cmd-final":"muted"));
        }
        const record=detections.find(o=>o.csv===file.name||o.png===file.name);
        if(record)title.append(node("small",record.name+" · "+record.count+" 个候选坑","muted"));
        row.append(title,node("small",humanBytes(file.size),"muted"));
        if(file.issue||run.directory_issue){
          if(file.issue)row.append(node("small",file.issue,"error"));
          card.append(row);continue;
        }
        if(record&&file.name===record.png)
          row.append(button("查看标注图",()=>showDetection(run,file,record)));
        if((run.engine==="custom"||flow)&&run.status==="succeeded"&&/\.csv$/i.test(file.name))
          row.append(button("查看表格",()=>showTable(run,file)));
        if(file.importable&&run.status==="succeeded"){
          if(registered(run,file)){
            const view=button("已登记 · 在本地输入查看",()=>locateOutput(owner,run,file));
            view.dataset.locateInput=file.name;
            row.append(view);
          }else{
            const add=button(file.removed?"已移除 · 重新登记":"登记到本地输入",()=>{
              if(live(owner)&&runs.includes(run))return runAction(run,"register",file.name);
            });
            add.disabled=registering(run)||importing.has(run.id+"/"+file.name);row.append(add);
          }
        }
        card.append(row);
      }
      contents.push(card);
    }
    container.replaceChildren(...contents);container.scrollTop=scroll;
    if(queueRun){
      const match=contents.find(x=>x.dataset.run===queueRun);
      if(match){match.tabIndex=-1;match.focus();match.scrollIntoView({block:"nearest"});queueRun=null;}
    }
  }
  async function refreshHistory(){
    clearTimeout(timer);
    const owner=generation,ticket=++historyTicket;
    try{
      const result=await request("history");
      if(!live(owner)||historyTicket!==ticket)return;
      runs=result.map(historyEntry);
      const submitted=el("message").dataset.submitted;
      if(el("message").dataset.historyError||submitted&&runs.some(run=>run.id===submitted))message();
      pipeline.history(runs.filter(run=>run.status!=="invalid"));
      const count=runs.filter(active).length;
      el("active").textContent=count?" · "+count:"";
      if(showHistory)drawHistory();
      if(count||runs.some(registering))timer=setTimeout(refreshHistory,1800);
      await syncRegisteredInputs();
    }catch(error){
      if(!live(owner)||historyTicket!==ticket)return;
      if(showHistory){
        message("读取运行记录失败，稍后自动重试。"+error.message,true);
        el("message").dataset.historyError="1";
      }
      if(showHistory||runs.some(active)||runs.some(registering))timer=setTimeout(refreshHistory,5000);
    }
  }
  function tab(history){
    if(history)custom.cancelImport();
    showHistory=history;
    el("history").hidden=!history;el("browser").hidden=history;
    el("runs").setAttribute("aria-pressed",String(history));
    el("browse").setAttribute("aria-pressed",String(!history));
    message();
    if(history){drawHistory();refreshHistory();}
  }
  function setInputs(files){
    inputs=[...files].sort((a,b)=>Number(b.selected)-Number(a.selected));
    byId=new Map(inputs.map(f=>[f.id,f]));
  }
  function close(){
    if(pipeline.visible())restorePipeline=true;
    pipeline.close();
    if(task!==current?.id){draft=null;customDrafts.clear();}
    else if(definition?.runnable&&!definition.spec)draft={name:selected,params:readParams(false,true)};
    generation++;clearTimeout(timer);clearDetail();
    el("picker").close();el("preset-dialog").close();el("table-dialog").close();imageDialog.close();custom.close();
  }
  let returnToGround=null,detectRequest=null;
  // 只在成功切换任务后丢弃草稿，离开命令库再返回原任务时继续编辑。
  function resetTask(){
    close();
    task=selected=draft=picker=requested=queueRun=returnToGround=detectRequest=null;
    restorePipeline=goPipeline=showHistory=false;
    checked.clear();customDrafts.clear();items=[];runs=[];sets=[];setInputs([]);
    pipeline.reset(null,[],[]);
    el("browser").inert=true;
    el("list").replaceChildren();el("history").replaceChildren();
  }
  el("ground-back").onclick=()=>{
    const origin=returnToGround;
    if(!origin||origin.task!==current?.id)return;
    returnToGround=null;
    window.controlUI.useInputs(origin.ids,[],{run:origin.run,version:origin.version,resume:origin});
  };
  async function open(){
    const changed=task!==current.id;
    if(returnToGround?.task!==current.id)returnToGround=null;
    el("ground-back").hidden=!returnToGround;
    const detect=detectRequest;detectRequest=null;
    close();task=current.id;
    const owner=generation;
    el("browser").inert=true;
    if(changed||requested){
      restorePipeline=false;
      selected=requested;requested=null;showHistory=false;
      resetFilters();
    }
    if(goPipeline){
      goPipeline=false;restorePipeline=true;engine="workflow";showHistory=false;
      selected=null;
    }
    items=[];runs=[];sets=[];importing=new Set();setInputs([]);
    el("active").textContent=el("prefix").textContent=el("count").textContent="";
    el("list").replaceChildren();el("history").replaceChildren();
    tab(showHistory||!!queueRun);message("正在读取本机命令和任务输入…");
    try{
      const write=pipeline.writing();
      const catalog=await request("");
      if(!live(owner))return;
      message();items=catalog.items;setInputs(catalog.inputs);
      pipeline.reset(task,items,catalog.pipelines||[],write);
      el("browser").inert=false;
      if(!items.length)message("没有可用的命令说明。请检查本机环境后刷新。");
      el("prefix").textContent=el("prefix").title=catalog.prefix||"未检测到科研环境";
      setEngine(engine);
      if(restorePipeline&&engine==="workflow"&&!showHistory)pipeline.reopen();
      restorePipeline=false;
      if(!selected&&!pipeline.visible())selected=(items.find(i=>i.name==="crop")||items.find(i=>i.runnable)||items[0])?.name;
      if(selected&&!items.some(i=>i.name===selected)){
        message("当前科研环境未提供 "+selected+" 的说明，请检查环境。",true);
        el("search").value=selected;
      }
      if(detect&&returnToGround&&items.some(i=>i.name==="yolo_crater")){
        openCrater("yolo_crater",{IMAGES:detect},
          "已带入 "+detect.length+" 景同版正射图。运行完成后，点击「返回地形辅助构网」选择检测表。");
      }else filterList();
      el("list").querySelector("[aria-current=true]")?.scrollIntoView({block:"nearest"});
      if(!showHistory)refreshHistory();else {drawHistory();syncRegisteredInputs();}
    }catch(error){if(live(owner))report(error);}
  }
  for(const b of el("engine").children)b.onclick=()=>{
    if(engine===b.dataset.engine){
      if(engine==="workflow")pipeline.resumeCurrent({allowBlank:true});
      return;
    }
    if(pipeline.visible())clearDetail();
    el("category").value="";
    if(b.dataset.engine==="workflow"){el("search").value="";el("runnable").checked=false;}
    setEngine(b.dataset.engine);
    if(engine==="workflow")pipeline.resumeCurrent({allowBlank:true});
    filterList();
    el("list").querySelector("[aria-current=true]")?.scrollIntoView({block:"nearest"});
  };
  el("search").oninput=el("category").onchange=el("runnable").onchange=filterList;
  el("runs").onclick=()=>tab(true);el("browse").onclick=()=>tab(false);
  el("refresh").onclick=()=>showHistory?refreshHistory():open();
  el("environment").onclick=()=>$("environment").click();
  let queueRun=null,goPipeline=false;
  window.commandsUI={open,close,resetTask,unsaved:()=>custom.unsaved()||pipeline.unsaved(),pipelineInputs:pipeline.inputIDs,
    openPipeline(){
      queueRun=null;requested=null;goPipeline=true;
      window.workbenchView.show("commands-panel");
    },
    detectOrthos(ids,origin){
      queueRun=null;requested="yolo_crater";detectRequest=ids;returnToGround=origin;
      window.workbenchView.show("commands-panel");
    },
    showRun(id){queueRun=id;window.workbenchView.show("commands-panel");},
    show(name){queueRun=null;
    requested=name;
    window.workbenchView.show("commands-panel");
  }};
})();
