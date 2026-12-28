"use strict";
// 外部文档只在本次任务内暂存。完整记录始终与通过检查后才可运行的命令副本分开。
window.createPipelineExchange=({request,button,option,register,notice,locked,open,read,replace,inputNames,applyVariables})=>{
  const replay=false; // 暂时封存 AI 指南与实验包复现，保留标准流程。
  const el=k=>$("pwf-"+k),json=value=>JSON.stringify(value,null,2);
  const label=v=>typeof v==="string"?v:v==null?"":JSON.stringify(v);
  const clone=v=>JSON.parse(JSON.stringify(v)),base=path=>path.split(/[\\/]/).pop();
  const api=(op,body={})=>request("pipelines/"+op,body);
  const named=(id,n)=>{n.id="pwf-"+id;return n;};
  const act=(id,t,f,cls)=>named(id,button(t,f,cls));
  const line=(...parts)=>{const r=node("div",undefined,"pwf-line");r.append(...parts);return r;};
  const gap=()=>node("span",undefined,"spacer");
  const text=(t,cls="muted")=>node("p",t,cls);
  const field=(id,placeholder,value="")=>{
    const f=named(id,node("input"));f.value=value;f.placeholder=placeholder;
    f.setAttribute("aria-label",placeholder);f.autocomplete="off";return f;
  };
  const pick=(id,hint,value="")=>{
    const input=field(id,hint,value),bar=line(input),native=window.webkit?.messageHandlers?.chooseDirectory;
    if(native)bar.append(button("浏览…",e=>{if(e.isTrusted)native.postMessage(input.id);}));
    return bar;
  };
  const fold=(title,child)=>{
    const box=node("details");box.append(node("summary",title),child);return box;
  };
  const wrap=(...parts)=>{const area=node("section",undefined,"pwf-card");area.append(...parts);return area;};
  const dialog=named("dialog",node("dialog")),heading=named("heading",node("h2"));
  dialog.setAttribute("aria-labelledby",heading.id);
  const panel=named("panel",node("div")),msg=named("feedback",node("p")),footer=named("footer",line());
  const exit=act("close","关闭",()=>close());
  msg.setAttribute("role","status");
  dialog.append(line(heading,gap(),exit),panel,msg,footer);document.body.append(dialog);
  let pack=null,dirty=false,working=false,epoch=0,directory="",extracted="",tab="";
  let filters={};
  const chosen=new Set();
  const report=(t="",error=false)=>{
    msg.hidden=!t;msg.className=error?"error":"muted";msg.textContent=t;
  };
  function close(){
    epoch++;working=false;dialog.close();panel.inert=footer.inert=exit.disabled=false;
  }
  function show(title,...children){
    heading.textContent=title;
    panel.replaceChildren(...children);panel.scrollTop=0;footer.replaceChildren();report();
    if(!dialog.open)dialog.showModal();
  }
  async function job(action){
    if(working||locked())return;
    const stamp=epoch;
    working=true;panel.inert=footer.inert=exit.disabled=true;
    const live=()=>stamp===epoch&&dialog.open&&read().task===current?.id;
    try{await action(live);}
    catch(err){if(live())report(err.message||String(err),true);}
    finally{if(stamp===epoch){working=false;panel.inert=footer.inert=exit.disabled=false;}}
  }
  dialog.oncancel=e=>{e.preventDefault();if(!working)close();};
  function origin(ref){
    const bar=el("origin");bar.replaceChildren();bar.hidden=!ref;
    if(!ref)return;
    bar.append(node("span",ref.caption));
    if(replay&&ref.package&&pack?.source.sha256===ref.package)bar.append(button("查看原包",()=>view()));
    if(ref.review?.length)bar.append(fold("需核对 "+ref.review.length+" 项",text(ref.review.join("\n"),"pwf-warning")));
    if(ref.issues?.length)bar.append(button("检查基础配置",()=>window.setupUI.open()));
  }
  function library(){
    show("内置流程模板",text("正在检查当前环境与模板命令…"));
    job(async live=>{
      const {items}=await api("builtins");
      if(!live())return;
      const query=field("filter","按名称、传感器或命令搜索");
      const grid=named("templates",node("div"));
      function filter(){
        grid.replaceChildren();
        for(const item of items){
          const chain=item.recipe.steps.map(s=>s.name).join(" → ");
          if(![item.title,item.description,chain].join(" ").toLowerCase().includes(query.value.trim().toLowerCase()))continue;
          const use=button("使用副本",()=>edit(item.recipe,{caption:"模板副本 · "+item.inputs+
            (item.issues.length?" · "+item.issues.join(" / "):""),issues:item.issues}),"primary");
          use.dataset.template=item.id;
          const box=wrap(line(node("strong",item.title),gap(),use),
            text(item.description),node("code",chain),text("输入 · "+item.inputs));
          if(item.issues.length)box.append(text(item.issues.join(" / "),"pwf-warning"));
          grid.append(box);
        }
        if(!grid.children.length)grid.append(text("没有匹配的内置流程。"));
      }
      query.oninput=filter;filter();
      show("内置流程模板",line(query),text("选择模板后编辑自己的副本。运行前请核对输入级别和辅助数据。"),grid);
      footer.append(button("基础配置",()=>{close();window.setupUI.open();}),gap(),button("导入流程文件",importFile));
    });
  }
  async function edit(recipe,ref){
    if(locked())return;
    const stamp=epoch;
    const opened=await open({recipe},[],false,ref);
    if(opened&&epoch===stamp){
      close();
      const {index,definitions}=read();
      if(definitions[index]?.controlOnly)focusRepair();
    }
  }
  function importFile(){
    if(locked())return;
    show("导入流程文件",text(replay?"选择标准 PWF、完整草稿 JSON 或 ZIP。只读取步骤和附件，不运行命令或自动登记程序。":"选择标准流程 JSON 文件，打开后可编辑步骤和参数。"),
      pick("source",replay?"输入 .json 或 .zip 文件的绝对路径":"输入标准流程 .json 文件的绝对路径"));
    const load=act("read","读取流程",()=>job(async live=>{
      const path=el("source").value;
      if(!path.trim())throw Error("请先选择本机流程文件。");
      if(path!==path.trim())throw Error("流程文件路径首尾有空格，请核对路径和扩展名。");
      if(!replay&&!/\.json$/i.test(path))throw Error("请选择标准流程 JSON 文件。");
      if(dirty&&!confirm("当前流程包有尚未导出的改动。确定放弃更改并读取另一个文件吗？"))return;
      report("正在核对文件与步骤…");
      const incoming=await api("read-file",{path});
      if(!live())return;
      if(!replay&&(!incoming.recipe||incoming.draft||incoming.files.length))throw Error("请使用含 title 和 steps 的标准流程 JSON 文件。");
      pack=incoming;dirty=false;extracted="";tab="";chosen.clear();filters={};el("open-package").hidden=!replay;
      origin(read().origin);view();
    }),"primary");
    el("source").onkeydown=e=>{if(e.key==="Enter")load.click();};
    if(replay)footer.append(button("导出 AI 编写指南",()=>save("guide")));
    footer.append(gap(),load);
  }
  function recipeRow(recipe,file){
    const issues=recipe.steps.map((s,i)=>!runnable(s.name)?
      "第 "+(i+1)+" 步 "+s.name+(controlOnly(s.name)?"（转控制网核对）":""):null).filter(Boolean);
    const filename=pack.files.length?file:base(pack.source.path);
    const frag=pack.draft?.fragments.find(f=>f.file===file);
    const hint=Array.isArray(frag?.requires)?frag.requires.map(label).join(" · "):label(frag?.requires);
    const openCopy=button("打开编辑",()=>edit(recipe,{caption:"文件副本 · "+filename+(hint?" · "+hint:""),package:pack.source.sha256,file}),"primary");
    openCopy.dataset.file=file;
    const box=wrap(line(node("strong",recipe.title),gap(),openCopy),
      node("code",recipe.steps.map(s=>s.name).join(" → ")),text(filename+" · "+recipe.steps.length+" 步"));
    if(hint)box.append(text("前提 · "+hint));
    if(frag?.scenes?.length)box.append(fold("原记录涉及的影像 · "+frag.scenes.length,node("pre",json(frag.scenes))));
    if(issues.length)box.append(text("需核对命令 · "+issues.join("、")+"。可先编辑并另存文件。","pwf-warning"));
    return box;
  }
  function view(which=tab){
    if(!pack)return;
    const {source,recipe,draft,fragments,files,warnings,verified}=pack;
    const options=[];
    if(recipe||fragments.length)options.push(["recipes","标准流程 · "+(fragments.length+Number(!!recipe))]);
    if(draft)options.push(["draft","完整流程 · "+draft.steps.length]);
    if(draft||files.some(f=>f.path.endsWith(".py")))options.push(["audit","识别专业命令"]);
    if(files.length)options.push(["files","附件与清单 · "+files.length]);
    tab=options.some(([key])=>which===key)?which:options[0][0];
    const tabs=named("tabs",line());
    for(const [key,title] of options){
      const b=act("tab-"+key,title,()=>view(key));
      b.setAttribute("aria-pressed",String(tab===key));tabs.append(b);
    }
    const content=named("content",node("div"));
    show("流程文件"+(dirty?" · 修改待导出":""),text(base(source.path)+(files.length?
      (verified?" · 文件清单已核对":" · 文件清单未完全核验")+" · 附件未执行":""),"pwf-summary"),tabs,content);
    if(warnings.length)content.append(fold(warnings.length+" 项需核对",text(warnings.join("\n"),"pwf-warning")));
    if(tab==="audit")auditView(content);
    else if(tab==="recipes"){
      if(replay)content.append(text("优先打开标准流程，选择输入并检查。片段只覆盖部分操作，请对照完整流程核实前提。"));
      if(recipe)content.append(recipeRow(recipe,"workflow.pwf.json"));
      for(const f of fragments)content.append(recipeRow(f.recipe,f.file));
    }else if(tab==="draft")draftView(content,draft);
    else showFiles(content,files);
    footer.append(button("读取其他文件",importFile));
    if(replay)footer.append(gap(),act("save-package","导出副本",()=>save("package"),"primary"));
  }
  function auditView(content){
    const digest=pack.source.sha256;
    content.append(text("只读检查原文件的命令参数和 Python 调用，不执行脚本。线索可能重复或来自其他试验分支，实际采用情况请对照日志。"));
    report("正在核对原包摘要与本机命令定义…");
    job(async live=>{
      const data=await api("audit",{source:pack.source});
      if(!live()||pack.source.sha256!==digest||!content.isConnected)return;
      const {items}=data;
      const q=field("command-filter","搜索命令、原步骤编号或文件名");
      const choice=named("command-kind",node("select"));
      choice.setAttribute("aria-label","按命令线索来源筛选");
      const match=(r,k)=>!k||!!(k==="candidate"?r.candidate:r.evidence===k);
      for(const [k,t] of [["","全部线索"],["candidate","可建编辑副本"],["draft","原流程参数"],["source","脚本调用"],["help","帮助与版本"]])
        choice.append(option(k,t+" · "+items.filter(r=>match(r,k)).length));
      const list=node("div"),selected=new Set();
      const create=act("extract-steps","生成命令副本",()=>{
        const taken=items.filter(r=>selected.has(r));
        if(!taken.length||taken.length>32)return;
        const steps=taken.map(r=>clone(r.candidate));
        const review=taken.flatMap((r,i)=>r.issues.map(t=>(i+1)+". "+r.name+" · "+t));
        const caption="仅带入识别出的参数。请核对顺序、分支和动态值，逐步绑定输入与上游。";
        if(!confirm(caption+"\n\n"+steps.map(s=>s.name).join(" → ")+(review.length?"\n\n"+review.slice(0,6).join("\n")+
          (review.length>6?"\n另有 "+(review.length-6)+" 项，见副本说明。":""):"")+"\n\n继续生成可编辑副本吗？"))return;
        edit({title:("待核对 · "+(pack.draft?.title||base(pack.source.path))).slice(0,64),steps},
          {caption,package:pack.source.sha256,review});
      },"primary");
      const count=()=>{
        create.disabled=!selected.size||selected.size>32;
        create.textContent="生成命令副本（"+selected.size+" / 32）";
      };
      const desc="检查 "+data.files_scanned+" 个 Python 文件 · "+items.length+" 条线索 · "+items.filter(i=>i.candidate).length+" 条可转为待编辑步骤";
      content.append(node("strong",desc),text("勾选后按列表顺序生成副本。不会自动绑定影像、补猜参数或修改原包。"),
        named("filters",wrap(line(q,choice),line(button("取消选择",()=>{selected.clear();draw();}),gap(),create))),list);
      function draw(){
        list.replaceChildren();
        const word=q.value.trim().toLowerCase();
        for(const r of items){
          if(!match(r,choice.value)||![r.name,r.engine,r.source,r.step_id].join(" ").toLowerCase().includes(word))continue;
          const source=r.source+(r.line?" · 第 "+r.line+" 行":"");
          const origin={draft:"流程记录",source:"脚本线索",help:"帮助或版本"}[r.evidence];
          const bar=line(node("strong",[r.engine,r.name,r.step_id].filter(Boolean).join(" · ")),gap(),node("span",origin,"cmd-tag"));
          const card=wrap(bar,text(source),node("code",r.argv.join(" ")));
          if(r.candidate){
            const pick=node("input");pick.type="checkbox";pick.checked=selected.has(r);
            pick.setAttribute("aria-label","提取 "+r.name+" 的参数");
            pick.onchange=()=>{if(pick.checked)selected.add(r);else selected.delete(r);count();};
            bar.prepend(pick);
            card.append(fold("查看可带入的参数",node("pre",json(r.candidate.params))));
          }
          if(r.issues.length)card.append(text(r.issues.join(" · "),"pwf-warning"));
          const step=pack.draft?.steps.find(s=>s.id===r.step_id);
          if(step&&r.name==="jigsaw"&&commandName(step)==="jigsaw"&&r.evidence==="draft")card.append(jointAction(step));
          if(step)card.append(button("对照原步骤",()=>{tab="draft";filters.q=step.id;filters.missing=false;filters.status="";editDraft(step);}));
          list.append(card);
        }
        if(!list.children.length)list.append(text(items.length?"没有匹配的命令。":"未识别到受支持的命令行。可查看完整流程或让 AI 按指南提供标准 PWF。"));
        count();
      }
      q.oninput=choice.onchange=draw;draw();
      report(data.warnings.join(" · ")||(data.truncated?"已达到扫描上限，未覆盖所有文件。":""),data.truncated);
    });
  }
  function showFiles(content,files){
    const member=named("member",node("select"));
    member.setAttribute("aria-label","包内文件");
    const filter=field("member-filter","按目录或文件名搜索 "+files.length+" 项");
    const body=named("member-content",node("pre"));
    member.onchange=()=>body.textContent="";
    content.append(text("请先检查来源及脚本内容。提取会建立独立子目录，不安装环境，也不运行程序。"),
      line(filter),line(member,act("read-member","查看文本",()=>job(async live=>{
        const result=await api("read-member",{source:pack.source,file:member.value});
        if(live()){body.textContent=result.text;report("");}
      }))),body,pick("extract-dir","选择已存在的提取目录",directory));
    const extract=all=>job(async live=>{
      const directory=el("extract-dir").value;
      if(!directory.trim())throw Error("请选择现有的提取目录。");
      if(!confirm("确认将"+(all?"全部文件":member.value)+"提取到新目录？只提取你信任的资料。"))return;
      const res=await api("extract-member",{source:pack.source,file:all?"":member.value,directory});
      if(live()){
        if(all)extracted=res.directory;
        report("已提取 · "+res.path+"。请核对程序、依赖和本机路径。");
      }
    });
    content.append(line(act("extract","提取此文件",()=>extract(false)),act("extract-all","提取全部",()=>extract(true))));
    filter.oninput=()=>{
      const q=filter.value.trim().toLowerCase();
      member.replaceChildren();
      for(const f of files)if(f.path.toLowerCase().includes(q))member.append(option(f.path,f.path+" · "+humanBytes(f.bytes)));
      const exact=files.find(f=>f.path.toLowerCase()===q);
      if(exact)member.value=exact.path;
      if(!q&&pack.readme)member.value=pack.readme;
      const empty=!member.options.length;
      el("extract").disabled=el("read-member").disabled=member.disabled=empty;
      body.textContent=empty?"无匹配文件":"";
    };
    filter.oninput();
  }
  const states={needs_adapter:"待适配",manual:"人工确认",needs_registration:"待登记",missing_source:"缺源码",
    missing_env:"缺环境",unverified:"待核验",checked:"原记录已检查"};
  const safeName=v=>typeof v==="string"&&/^[a-z][a-z0-9_]{0,63}$/.test(v);
  const runnable=name=>read().items.find(i=>i.name===name&&i.runnable);
  const commandName=step=>step.mapped_name||step.name;
  // 与流程依赖检查中的专用步骤对应。cnetcheck 和两种控制网格式转换可走普通命令。
  const controlOnly=name=>["jigsaw","pointreg","autoseed","mat2cnet"].includes(name)||
    /^cnet(2dem|2mat|add|combinept|diff|edit|extract|hist|merge|newradii|ref|split|stats|table|thinner|winnow)$/.test(name);
  // 外部记录与本机命令重名也需要人工核对，避免替换原算法。
  const external=step=>["script","external","algorithm"].includes(step.kind);
  const mapped=s=>s.kind!=="manual"&&(!external(s)||s.mapped_name)&&runnable(commandName(s));
  function selector(name){
    const combo=node("select");combo.setAttribute("aria-label","匹配本机可运行命令");
    combo.append(option("","选择本机可运行命令…"));
    for(const c of read().items)if(c.runnable)combo.append(option(c.name,c.name+" · "+(c.title||c.engine)));
    if(runnable(name))combo.value=name;
    return combo;
  }
  function address(step){
    const name=commandName(step);
    if(controlOnly(name))return "control";
    if(external(step)||String(name).startsWith("custom_"))return "custom";
    if(read().origin?.issues||read().items.some(o=>o.name===name))return "setup";
    if(!step.kind||step.kind==="command")return "custom";
    return "setup";
  }
  function jointAction(step){
    const values=step.edited_params||step.params||{},params=values.explicit||values;
    const title=window.jointUI.hasValues(params)?"去控制网核对联合平差参数":"前往控制网查看联合平差";
    return button(title,()=>{
      if(read().task!==current?.id)return;
      const ref={step:label(step.id||"jigsaw"),params};
      if(window.jointUI.offer(ref)){
        close();
        window.workbenchView.show("control-panel");
        if($("workspace").dataset.view==="control-panel")
          ($("cn-pwf").hidden?$("cn-build-tab"):$("cn-pwf").querySelector("span")).focus();
      }
    },"primary");
  }
  function resolution(step,panel){
    panel=panel||address(step);
    if(panel==="custom")return button("登记程序",()=>onboard(step));
    if(panel==="control"&&commandName(step)==="jigsaw")return jointAction(step);
    if(panel==="control")return button("前往控制网",()=>{
      close();document.querySelector('[data-section="control-panel"]')?.click();
    });
    if(panel==="aux")return button("检查辅助数据",()=>{close();window.dataCenter.openPipeline();});
    return button("基础配置",()=>{close();window.setupUI.open();});
  }
  function onboard(step){
    // 只从接口说明提取表单提示；忽略包内绝对路径、环境、执行参数和任意代码。
    const draftStep=pack?.draft?.steps.includes(step);
    const related=draftStep||read().origin?.package===pack?.source.sha256;
    const iface=related&&pack?.interfaces.find(x=>step.interface?x.file===step.interface:
      x.data.id===String(step.name).replace(/^custom_/,""))?.data||{};
    const id=label(iface.id||step.name).replace(/^custom_/,"").replace(/\.[^.]+$/,"");
    const spec={id:safeName(id)?id.slice(0,40):"",title:label(step.title||iface.title||step.name).slice(0,80),
      brief:label(iface.purpose).slice(0,1024),parameters:[]};
    const params=Array.isArray(iface.parameters)?iface.parameters:[];
    for(const p of params.slice(0,64)){
      if(!p||typeof p!=="object")continue;
      if((!p.flag&&!Number.isInteger(p.position))||(p.flag&&!/^--?[a-zA-Z0-9][a-zA-Z0-9_-]*$/.test(p.flag)))continue;
      if(!["integer","number","double","boolean","file","input","output","string"].includes(p.type))continue;
      const param={name:label(p.name).toUpperCase(),flag:label(p.flag),brief:label(p.brief||p.description),
        type:p.type==="number"?"double":p.type,
        required:p.required===true,multiple:p.multiple===true};
      for(const k of ["suffixes","options"])if(Array.isArray(p[k]))param[k]=p[k].filter(s=>typeof s==="string");
      for(const k of ["minimum","maximum"])if(Number.isFinite(p[k]))param[k]=p[k];
      if(p.default!=null)param.preset=label(p.default);
      spec.parameters.push(param);
    }
    const entryMatches=!iface.entry||label(iface.entry)===step.source||label(iface.entry)===base(label(step.source));
    if(extracted&&entryMatches&&pack.files.some(f=>f.path===step.source)&&/^scripts\/.+\.py$/i.test(step.source))
      spec.program=extracted+"/"+step.source;
    const omitted=params.length-spec.parameters.length;
    const info=(entryMatches?"":"入口与源码文件名不一致，请手动选择真实程序。\n")+
      (omitted?omitted+" 项配置缺乏明确的命令行映射或类型不受支持，未自动填入。请先核对接口。\n":"");
    if(!confirm(info+"只登记你信任的程序。请先核对源码、参数顺序和本机依赖。登记后仍需检查流程，不会立即执行。"))return;
    close();register(spec,name=>{
      if(draftStep&&pack?.draft?.steps.includes(step))editDraft(step,name);
    });
  }
  function draftView(content,draft){
    const selected=chosen,list=node("div");
    const filter=field("draft-filter","搜索步骤、命令或编号",filters.q||"");
    const missing=named("missing",node("input"));missing.type="checkbox";missing.checked=!!filters.missing;
    const status=named("status",node("select"));
    status.setAttribute("aria-label","按原记录接入状态筛选");
    status.append(option("","原记录状态 · 全部 "+draft.steps.length+" 步"));
    for(const [key,name] of Object.entries(states)){
      const n=draft.steps.filter(s=>s.status===key).length;
      if(n)status.append(option(key,name+" · "+n));
    }
    status.value=filters.status||"";
    const check=node("label",undefined,"check");check.append(missing,"仅看待处理");
    const summary=text("原始调用作追溯记录。请核对输入与依赖，勾选步骤可以生成工作台副本。");
    const create=act("convert","生成编辑副本",()=>convert(draft,selected));
    const all=act("select-draft","勾选所列",()=>{for(const e of list.querySelectorAll("input[type=checkbox]"))if(!e.checked)e.click();});
    function counts(){
      create.disabled=!selected.size||selected.size>32;
      create.textContent="生成编辑副本（"+selected.size+"）";
      if(selected.size>32)report("每个工作台副本最多 32 步，请按可独立处理的范围选取。整组运算不可按景拆散。",true);
      else report();
    }
    const clear=button("取消勾选",()=>{selected.clear();draw();});
    const notes=fold("原始输入、目标与缺项 · "+draft.issues.length+" 项",node("pre",json({inputs:draft.inputs,targets:draft.targets,issues:draft.issues})));
    const actions=named("filters",node("div"));
    actions.append(line(filter,status,check),line(all,clear,gap(),create));
    content.append(line(node("strong",draft.title)),summary,notes,actions,list);
    const issues=new Map();
    for(const issue of draft.issues){const a=issues.get(issue.step_id)||[];a.push(issue);issues.set(issue.step_id,a);}
    function draw(){
      Object.assign(filters,{q:filter.value,missing:missing.checked,status:status.value});
      list.replaceChildren();
      for(const s of draft.steps){
        const name=commandName(s),defined=mapped(s),problem=issues.has(s.id)||!defined||s.blocked_by?.length||s.status!=="checked";
        if(status.value&&status.value!==s.status)continue;
        if(missing.checked&&!problem)continue;
        if(![s.id,s.name,s.title,name].map(label).join(" ").toLowerCase().includes(filter.value.trim().toLowerCase()))continue;
        const pick=node("input");pick.type="checkbox";pick.checked=selected.has(s.id);pick.setAttribute("aria-label","选择步骤 "+s.id);
        pick.onchange=()=>{if(pick.checked)selected.add(s.id);else selected.delete(s.id);counts();};
        const tag=s.kind==="manual"?"人工确认":Object.hasOwn(states,s.status)?states[s.status]:"需核对";
        const row=wrap(line(pick,node("strong",s.id+" · "+label(s.title||s.name)),gap(),
          node("span",tag,"cmd-tag"),button("核对与编辑",()=>editDraft(s))));
        row.dataset.step=s.id;
        row.append(text([label(name),defined?"本机有此命令":"",s.depends_on?.length?"依赖 "+s.depends_on.join("、"):"",
          s.blocked_by?.length?"受阻于 "+s.blocked_by.join("、"):""].filter(Boolean).join(" · ")));
        const parts=pack.fragments.filter(f=>draft.fragments.some(ref=>ref.file===f.file&&Array.isArray(ref.step_ids)&&ref.step_ids.includes(s.id)));
        if(parts.length){
          const folder=node("div");
          const more=fold("可用标准片段 · "+parts.length,folder);
          more.ontoggle=()=>{if(more.open&&!folder.children.length)for(const f of parts)folder.append(recipeRow(f.recipe,f.file));};
          row.append(more);
        }
        for(const issue of issues.get(s.id)||[])row.append(text([issue.reason,issue.action].map(label).filter(Boolean).join(" · "),"pwf-warning"));
        list.append(row);
      }
      if(!list.children.length)list.append(text("无匹配步骤"));
      counts();
    }
    filter.oninput=status.onchange=missing.onchange=()=>{
      draw();filters.scroll=panel.scrollTop=0;
    };
    draw();
    panel.scrollTop=filters.scroll||0;
  }
  function editDraft(s,newName){
    if(!newName)filters.scroll=panel.scrollTop;
    const combo=selector(newName||s.mapped_name||(!external(s)?s.name:""));
    const box=wrap(node("strong","关联本机命令"),line(combo));
    if(s.kind==="manual")box.replaceChildren(text("人工步骤仅作记录，不能作为命令运行。"));
    else if(!newName&&!mapped(s))box.append(resolution(s));
    const fields=named("field-hint",text(""));
    box.append(fields);
    const inputs=[];
    for(const [key,ref] of Object.entries(s.inputs)){
      const f=field("input-"+inputs.length,"输入参数名",s.input_names?.[key]||key);
      f.maxLength=64;inputs.push([key,f]);
      box.append(line(node("code",key+" ← "+label(ref)),f));
    }
    if(inputs.length)box.append(text("左侧为原始输入和数据编号，右侧填写对应的本机输入参数名。只改副本中的名称。"));
    combo.onchange=async()=>{
      const name=combo.value;fields.textContent="";
      if(!name)return;
      try{
        const def=await request("detail/"+encodeURIComponent(name));
        if(combo.value!==name||!fields.isConnected)return;
        const names=def.parameters.filter(p=>!p.blocked);
        const keys=m=>names.filter(m).map(p=>p.name+(p.required?"*":"")).join("、")||"无";
        fields.textContent="输入 · "+keys(p=>["input","file","run"].includes(p.mode))+
          "\n参数与输出 · "+keys(p=>!["input","run"].includes(p.mode))+"　* 必填";
      }catch(e){if(combo.value===name)fields.textContent=e.message;}
    };
    const params=named("params",node("textarea"));
    params.value=json(s.edited_params||s.params);params.rows=6;params.spellcheck=false;
    params.setAttribute("aria-label","副本参数 JSON");
    const notes=field("notes","核对备注，如依赖版本或缺失材料",label(s.review_note));
    const buttons=line(),source=named("reference",node("pre"));
    for(const [field,title] of [["source","查看源码"],["interface","查看接口说明"]]){
      const file=s[field];
      if(file&&pack.files.some(f=>f.path===file)){
        buttons.append(act("inspect-"+field,title,()=>job(async live=>{
          source.textContent="";
          const result=await api("read-member",{source:pack.source,file});
          if(live()){source.textContent=file+"\n"+result.text;report();}
        })));
      }
    }
    if(buttons.children.length)buttons.append(button("收起",()=>source.textContent=""));
    show(s.id+" · "+label(s.title||s.name),text("编辑值另行保存，保留原始参数与证据。导出 ZIP 可带走完整修订记录。"),
      buttons,source,box,node("strong","副本参数 · JSON"),params,notes,fold("原始调用、输入输出与依据",node("pre",json(s))));
    if(s.kind!=="manual")combo.onchange();
    footer.append(button("取消",()=>view()),gap(),act("keep","应用到草稿",()=>{
      let obj;
      try{obj=JSON.parse(params.value);}
      catch(e){report("参数 JSON 有误 · "+e.message,true);return;}
      if(!obj||Array.isArray(obj)||typeof obj!=="object"){report("参数必须为 JSON 对象。",true);return;}
      const names=Object.create(null),seen=new Set();
      for(const [key,f] of inputs){
        const alias=f.value.trim();
        if(!alias||seen.has(alias)||Object.hasOwn(obj,alias)){
          report("输入名称不能为空或与其他输入、参数重复。",true);return;
        }
        seen.add(alias);
        if(alias!==key)names[key]=alias;
      }
      if(Object.keys(names).length)s.input_names=names;else delete s.input_names;
      s.edited_params=obj;s.review_note=notes.value;
      if(combo.value&&s.kind!=="manual")s.mapped_name=combo.value;else delete s.mapped_name;
      dirty=true;view();
    },"primary"));
  }
  function convert(draft,selected){
    // 只映射直接、唯一的输入关系。无法解释的中间产物必须在用户明确绑定前停下。
    const recipe={title:draft.title.slice(0,64),steps:[]},outputs=new Map(),indices=new Map(),ids=[];
    const original=new Set(draft.inputs.map(f=>f.id)),unresolved=[];
    for(const s of draft.steps){
      if(!selected.has(s.id))continue;
      const name=commandName(s),params=Object.create(null),bindings=Object.create(null);
      if(!mapped(s)||!safeName(name))return report(s.id+" 无法转换。请先在「核对与编辑」中关联可运行命令，人工步骤请留在草稿。",true);
      for(const [key,v] of Object.entries(s.edited_params||s.params)){
        if(!/^[A-Z][A-Z0-9_]*$/.test(key)||v==null||typeof v==="object")
          return report(s.id+" · "+key+" 请核对参数标识和取值，复杂参数需在接口中定义。",true);
        params[key]=String(v);
      }
      for(const [role,raw] of Object.entries(s.inputs)){
        const key=s.input_names?.[role]||role;
        if(!/^[A-Z][A-Z0-9_]*$/.test(key)||Object.hasOwn(params,key)||Object.hasOwn(bindings,key)){unresolved.push(s.id+" · "+key);continue;}
        const name=Array.isArray(raw)&&raw.length===1?raw[0]:raw;
        if(original.has(name)&&Object.keys(s.inputs).length===1&&s.scope==="each")bindings[key]={kind:"each"};
        else if(outputs.has(name)){
          const src=outputs.get(name);
          if(typeof src.output==="string"&&/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(src.output)&&src.scope===s.scope){
            bindings[key]={kind:"step",step:src.step,output:src.output};
          }else unresolved.push(s.id+" · "+key);
        }else unresolved.push(s.id+" · "+key);
      }
      for(const dep of new Set([...(s.depends_on||[]),...(s.blocked_by||[])]))if(!indices.has(dep)||!Object.values(bindings).some(b=>b.step===indices.get(dep)))
        unresolved.push(s.id+" 依赖 "+dep);
      for(const [k,output] of Object.entries(s.outputs))
        outputs.set(k,{id:s.id,step:recipe.steps.length,scope:s.scope,output});
      ids.push(s.id);indices.set(s.id,recipe.steps.length);
      recipe.steps.push({name,params,bindings});
    }
    if(unresolved.length)return report("无法安全关联 "+unresolved.slice(0,6).join("、")+"。请勾选完整依赖，或使用已核对的独立 PWF 片段。",true);
    if(recipe.steps.length&&confirm("生成 "+recipe.steps.length+" 步的独立副本？仅转入已明确的参数和连线，原始程序、运行状态和日志留在流程包。请核对参数再运行。"))
      edit(recipe,{caption:"完整草稿的编辑副本 · "+ids.join("、"),package:pack.source.sha256,ids});
  }
  function save(kind){
    const guide=kind==="guide",archive=kind==="package",currentFlow=read();
    const ref=currentFlow.origin,associated=!!(pack&&ref?.package===pack.source.sha256);
    const doc=archive||associated?pack:null;
    const type=named("format",node("select"));
    type.setAttribute("aria-label","导出格式");
    if(guide)type.append(option("guide","AI 编写指南 · MD"),option("kit","一次导出指南、命令清单和示例 · ZIP"),
      option("catalog","本机命令与参数清单 · JSON"));
    else{
      if(!archive||doc.recipe)type.append(option("recipe","仅标准流程 · JSON"));
      if(archive&&doc.draft)type.append(option("draft","仅完整草稿 · JSON"));
      if(replay)type.append(option("zip","流程包及附件 · ZIP"));
      if(archive)type.value="zip";
    }
    const filename=field("filename","新文件名"),info=text(""),attach=wrap();
    const pending=[],files=node("div"),place=field("destination","包内相对路径，如 scripts/filter.py");
    const path=pick("attachment","选择源码或配置文件的绝对路径");
    const setPlace=()=>{
      const name=base(el("attachment").value);
      place.value=!name?"":(/\.interface\.json$/i.test(name)?"commands/":/\.(json|txt|csv|toml|ya?ml|ini|cfg|md|xml)$/i.test(name)?"configs/":"scripts/")+name;
    };
    function attached(){
      files.replaceChildren();
      for(const [i,a] of pending.entries())files.append(line(node("code",a.file),gap(),button("移除",()=>{pending.splice(i,1);attached();})));
    }
    attach.append(node("strong","附带程序源码或配置 · 可选"),text("只选择有权分享的文本资料。请移除口令、密钥和私有路径。"),path,
      line(place,act("include","加入附件",()=>{
        const path=el("attachment").value,file=place.value;
        if(!path.trim()||!file||file!==file.trim()){report("请确认附件路径，包内名称首尾不能有空格。",true);return;}
        pending.push({path,file});attached();el("attachment").value=place.value="";report();
      })),files);
    const help=guide?"导出 AI 资料":"导出流程";
    show(help,line(type),info,node("strong","保存到现有目录"),pick("directory","本机目录绝对路径",directory),line(filename),attach);
    el("attachment").oninput=setPlace;
    const stem=guide?"":(archive?doc.draft?.title||doc.recipe.title:currentFlow.recipe.title).trim()
      .replace(/[\\/:*?"<>|]/g,"-").slice(0,52)||"workflow";
    type.onchange=()=>{
      const key=type.value;
      attach.hidden=key!=="zip";
      filename.value={guide:"AI_GUIDE.md",kit:"PWF-AI.zip",catalog:"commands.json",zip:stem+".pwf.zip",draft:stem+".draft.json",recipe:stem+".pwf.json"}[key];
      info.textContent={
        guide:"只导出说明。交给其他 AI 整理实验时，建议切换为 ZIP，一次带上本机可用命令、参数和示例。",
        kit:"交给整理流程的 AI。含本机命令清单、内置示例和逐景参数示例，不含影像或运行历史。含自定义命令标识，分享前请审阅。此资料包无需导入工作台。",
        catalog:"包含本机可用与只读命令、参数及自定义程序标识。对外分享前请审阅。",
        recipe:"只保存标准命令、参数和输入连接。不会导出影像或运行记录，请检查参数中的本机路径。",
        draft:"保留完整步骤、缺项和修订记录。单个 JSON 不含片段与附件。",
        zip:doc?"保留原包资料及片段，生成新的文件清单。"+(archive?"导出包内记录，不含编辑器中的另行修改。":"同时写入本次编辑的流程。"):
          "包含标准流程、说明和文件清单。附带的程序需在使用前检查并登记。"
      }[key];
    };
    type.onchange();
    const submit=act("write","确认导出",()=>job(async live=>{
      const dir=el("directory").value,name=filename.value,key=type.value;
      const ext=key==="guide"?".md":["kit","zip"].includes(key)?".zip":".json";
      if(name!==name.trim())throw Error("新文件名首尾不能有空格，请核对后再导出。");
      if(!dir.trim()||!name.toLowerCase().endsWith(ext)||/[\\/]/.test(name))throw Error("请填写目录和以 "+ext+" 结尾的新文件名。");
      if(key==="zip"&&el("attachment").value.trim())throw Error("请先点击「加入附件」，或清空未添加的文件路径。");
      directory=dir;
      const body={path:dir.replace(/\/$/,"")+"/"+name};
      if(!guide){
        if(key==="zip"){
          body.attachments=pending;
          if(doc?.files.length)body.source=doc.source;
          if(doc?.draft)body.draft=doc.draft;
          if(!archive&&ref?.file?.startsWith("fragments/")&&doc){
            body.fragments=[{file:ref.file,recipe:currentFlow.recipe}];
          }else if(!archive||doc.recipe)body.recipe=archive?doc.recipe:currentFlow.recipe;
        }else if(key==="draft")body.draft=doc.draft;
        else body.recipe=archive?doc.recipe:currentFlow.recipe;
      }
      report("正在导出并检查文件…");
      const result=await api(guide?"export-"+key:"write-file",body);
      if(!live())return;
      if(doc?.draft&&["draft","zip"].includes(key))dirty=false;
      report("已导出 "+result.path+(result.count?" · "+result.count+" 条命令":"")+
        (result.warnings?.length?" · "+result.warnings.join(" / "):""));
    }),"primary");
    if(archive)footer.append(button("返回流程包",()=>view()));
    footer.append(node("small","使用新文件名，不覆盖已有文件。","muted"),gap(),submit);
  }
  function diagnose(){
    show("检查流程依赖",text("正在检查本机命令、辅助数据与参数…"));
    job(async live=>{
      const {recipe}=read(),result=await api("diagnose",{recipe});
      if(!live())return;
      const count=result.items.filter(i=>i.issues.length).length;
      show("检查流程依赖",text((count?count+" 步需要处理":"已核对 "+recipe.steps.length+" 步")+" · 运行前仍需选择影像并检查流程，核对实际输入与相机数据。"));
      for(const problem of result.issues)panel.append(text(problem,"pwf-warning"));
      for(const item of result.items){
        const step=recipe.steps[item.index];
        const row=wrap(line(node("strong","第 "+(item.index+1)+" 步 · "+item.name),gap(),
          node("span",item.issues.length?"待处理":"已初查","cmd-tag "+(item.issues.length?"":"available"))));
        if(item.issues.length){
          row.append(text(item.issues.join("\n"),"pwf-warning"));
          const actions=line(button("定位步骤",()=>{
            close();$("pipeline-steps").children[item.index]?.querySelector("[aria-pressed]").click();
          }));
          if(item.panel&&item.panel!=="fields")actions.append(resolution(step,item.panel));
          row.append(actions);
        }
        panel.append(row);
      }
      if(result.items.some(item=>item.panel==="setup")||result.issues.length)
        footer.append(button("基础配置",()=>{close();window.setupUI.open();}));
      footer.append(gap(),button("重新检查",diagnose));
    });
  }
  function repair(step,def){
    const row=el("repair");row.replaceChildren();row.hidden=true;
    if(!step)return;
    const keys=new Set((def?.parameters||[]).filter(p=>!p.blocked||p.offline_only).map(p=>p.name));
    const bad=[...Object.keys(step.params),...Object.keys(step.bindings)].filter(k=>!keys.has(k));
    if(def?.runnable&&!bad.length)return;
    row.hidden=false;
    if(def?.controlOnly){
      const help=text(def.reason),go=resolution(step,"control");
      help.id="pwf-control-help";go.setAttribute("aria-describedby",help.id);
      row.append(help,go,fold("查看原始参数和连接",node("pre",json(step))));
      return;
    }
    row.append(text(!def?.runnable?def?.reason||"本机找不到这条命令，可登记或关联已有命令。":
      "以下字段在本机不可用 · "+bad.join("、"),"pwf-warning"),
      fold("查看原始参数和连接",node("pre",json(step))));
    if(def?.runnable){
      row.append(button("移除不支持的字段",()=>{
        if(!confirm("确认从副本移除 "+bad.join("、")+"？请核对处理含义。"))return;
        const updated=clone(step);
        for(const k of bad){delete updated.params[k];delete updated.bindings[k];}
        replace(updated);
      }));
    }else{
      const combo=selector(step.name);
      row.append(line(resolution(step),combo,button("关联命令",()=>{
        if(!combo.value||!confirm("用 "+combo.value+" 替换 "+step.name+"？原参数和输入连接保留，请逐项核对。"))return;
        replace({...step,name:combo.value});
      })));
    }
  }
  function focusRepair(){
    const go=el("repair").querySelector("button");
    if(!go)return;
    go.focus({preventScroll:true});
    el("repair").scrollIntoView({block:"center",inline:"nearest"});
  }
  function variables(){
    const {recipe,index}=read(),copy=clone(recipe),names=inputNames();
    const defaults=wrap(),overrides=wrap(),conditions=wrap();
    const globals=node("div"),rows=node("div"),scope=named("case",node("select"));
    const scenes=new Map(Object.entries(copy.cases||{}).map(([name,v])=>[name,Object.entries(v)]));
    const common=Object.entries(copy.variables||{});
    const caption=text("参数中可写 ${START}、${END-START+1}。逐景步骤还可用 ${INDEX}（从 1 开始）、${FILENAME}（含扩展名）和 ${STEM}（不含扩展名）。");
    const inputs=field("case-add","手动添加文件名，含扩展名");
    const render=(box,group)=>{
      box.replaceChildren();
      for(const [i,pair] of group.entries()){
        const name=field("var-"+box.id+"-"+i,"变量名，如 START",pair[0]);
        const value=field("val-"+box.id+"-"+i,"值，如 12",pair[1]);
        name.maxLength=64;value.maxLength=4096;
        name.oninput=()=>pair[0]=name.value.trim();
        value.oninput=()=>pair[1]=value.value;
        box.append(line(name,value,button("移除",()=>{group.splice(i,1);render(box,group);})));
      }
    };
    function add(box,group){
      group.push(["",""]);render(box,group);
      box.lastChild.firstChild.focus();
    }
    named("common",globals);named("overrides",rows);
    defaults.append(line(node("strong","全局变量"),gap(),act("add-common","新增变量",()=>add(globals,common))),
      text("变量名用大写英文字母开头，可含数字和下划线。每个值只替换一次。"),globals);
    render(globals,common);
    const extra=act("add-case","新增逐景值",()=>add(rows,scenes.get(scope.value)));
    const matched=text("");
    function selectScene(name){
      const keys=[...new Set([...names,...scenes.keys()])];
      scope.replaceChildren(...keys.map(k=>option(k,k)));
      if(name)scope.value=name;
      scope.disabled=extra.disabled=!keys.length;
      scope.onchange();
    }
    scope.setAttribute("aria-label","按输入文件名设置变量");
    scope.onchange=()=>{
      const name=scope.value;
      rows.replaceChildren();
      if(name&&!scenes.has(name))scenes.set(name,[]);
      if(name)render(rows,scenes.get(name));
      matched.textContent=!name?"导入影像后可直接选择，也可先手动填写文件名。":
        names.includes(name)?"本次输入 · 第 "+(names.indexOf(name)+1)+" 景":"本次输入中未找到该文件，设置将保留在流程内。";
    };
    selectScene();
    const addScene=()=>{
      const k=inputs.value.trim();
      if(!k||/[\\/]/.test(k)||[".",".."].includes(k))return report("请填写完整文件名，不含路径。",true);
      if(!scenes.has(k))scenes.set(k,[]);
      inputs.value="";selectScene(k);report();
      if(!scenes.get(k).length)extra.click();
    };
    overrides.append(node("strong","逐景覆盖"),text("同名变量优先使用本景设置。按文件名精确匹配，区分大小写，未命中沿用全局值。"),
      line(scope,extra),matched,rows,line(inputs,button("添加文件名",addScene)));
    conditions.append(node("strong","各步执行条件"),text('留空始终执行。可用 MODE == "crop" 或 INDEX >= 2。下游使用有条件的成果时也要核对其执行条件。'));
    copy.steps.forEach((s,i)=>{
      const input=field("when-"+i,"始终执行",s.when||"");input.maxLength=256;
      const label=node("label",(i+1)+". "+s.name);label.htmlFor=input.id;
      conditions.append(line(label,input));
    });
    show("变量与条件",caption,defaults,overrides,conditions);
    footer.append(button("取消",close),gap(),act("apply-vars","应用到流程",()=>{
      const check=pairs=>{
        const obj=Object.create(null);
        for(const [key,value] of pairs){
          if(!/^[A-Z][A-Z0-9_]{0,63}$/.test(key)||["INDEX","FILENAME","STEM"].includes(key))
            throw Error("请填写大写变量名，不能使用内置名称。");
          if(Object.hasOwn(obj,key))throw Error(key+" 重复，请在同一范围只填一次。");
          if(value.includes("${"))throw Error(key+" 不支持嵌套变量。");
          obj[key]=value;
        }
        return obj;
      };
      try{
        if(common.length)copy.variables=check(common);else delete copy.variables;
        const cases=Object.create(null);
        for(const [name,entries] of scenes)if(entries.length){
          try{cases[name]=check(entries);}catch(err){selectScene(name);throw Error(name+" · "+err.message);}
        }
        if(Object.keys(cases).length)copy.cases=cases;else delete copy.cases;
        copy.steps.forEach((s,i)=>{
          const expression=el("when-"+i).value.trim();
          if(expression)s.when=expression;else delete s.when;
        });
        close();applyVariables(copy);
      }catch(err){report(err.message,true);}
    },"primary"));
  }
  el("variables").onclick=variables;
  el("guide").hidden=!replay;
  if(replay)el("guide").onclick=()=>save("guide");
  el("export").onclick=()=>save("editor");
  el("import").onclick=importFile;
  el("open-package").onclick=()=>view();
  el("builtins").onclick=library;
  el("diagnose").onclick=diagnose;
  return {repair,focusRepair,controlOnly,origin,close,unsaved:()=>dirty,reset(){
    window.jointUI?.clearOffer();
    close();dirty=false;pack=null;tab="";extracted="";chosen.clear();el("open-package").hidden=true;origin(null);
  }};
};
