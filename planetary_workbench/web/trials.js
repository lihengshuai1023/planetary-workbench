"use strict";
(() => {
  const el=k=>$("prod-"+k);
  const keys=Array.from(el("matching").options,o=>o.value);
  const name=key=>Array.from(el("matching").options).find(o=>o.value===key)?.textContent.replace(/^ASP /,"")||key;
  const fmt=v=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumSignificantDigits:5}):"—";
  const size=v=>v>=1024**3?fmt(v/1024**3)+" GiB":fmt(v/1024**2)+" MiB";
  const percent=v=>v==null?"—":fmt(v)+"%";
  const checked=()=>keys.filter(k=>el("try-"+k).checked);
  const trial=()=>el("trial").checked&&!el("trial").disabled;
  const projected=()=>trial()?checked().some(k=>k.startsWith("map_")):el("matching").value.startsWith("map_");
  const reference=()=>projected()||trial()&&["flat","steep"].includes(el("zone").value);
  for(const key of keys){
    const lbl=node("label",undefined,"check"), input=node("input");
    input.type="checkbox"; input.id="prod-try-"+key;lbl.append(input,document.createTextNode(name(key)));el("variants").append(lbl);
  }
  const customUsed=()=>trial()?checked().includes("custom"):el("matching").value==="custom";
  const select=el("custom-id"),params=el("custom-fields"),hint=el("custom-hint");
  let registry=[],savedMatcher=null,loadTicket=0,listed=false,notifyChange=()=>{};
  const activeMatcher=()=>registry.find(r=>r.name===select.value);
  function capture(){
    const d=activeMatcher();
    if(!d)return savedMatcher;
    const p=Object.fromEntries([...params.querySelectorAll("[data-key]")].map(i=>[i.dataset.key,i.value]));
    return {name:d.name,spec_id:d.spec_id,params:p,lr_px:Number(el("custom-lr").value)};
  }
  function fieldsFor(saved){
    const d=activeMatcher();
    params.replaceChildren();
    if(!d){
      hint.textContent=saved?"程序定义已更改或移除，请重新选择并复核参数。":
        registry.length?"请选择已登记的可信程序。":"请进入「命令库 → 自定义 → 添加程序」，选择「用于立体密集匹配」或载入 SGBM 示例。保存后在此刷新。";
      return;
    }
    hint.textContent=d.reason||d.program;
    for(const f of d.fields){
      const label=node("label",f.name+(f.required?" *":""));
      const choices=f.type==="boolean"?["true","false"]:f.options;
      const input=node(choices?.length?"select":"input");
      if(choices?.length){
        input.append(new Option("使用默认",""));
        for(const v of choices)input.append(new Option(v,v));
      }else if(["integer","double"].includes(f.type)){
        input.type="number";input.step=f.type==="integer"?"1":"any";
        if(f.minimum!=null)input.min=f.minimum;
        if(f.maximum!=null)input.max=f.maximum;
      }else input.maxLength=2048;
      input.value=saved?.params?.[f.name]??f.preset??"";
      input.dataset.key=f.name;
      label.append(input);if(f.brief)label.append(node("small",f.brief));
      params.append(label);
    }
  }
  async function loadRegistry(saved){
    const ticket=++loadTicket,task=current?.id;
    listed=true;savedMatcher=saved;registry=[];params.replaceChildren();
    select.replaceChildren(new Option("正在读取命令库…",""));select.disabled=true;
    try{
      const list=await api("tasks/"+task+"/commands/dense-matchers");
      if(ticket!==loadTicket||current?.id!==task)return;
      registry=list;
      select.replaceChildren(new Option("选择已登记的程序",""),...list.map(d=>new Option(d.title,d.name)));
      const valid=saved&&list.find(m=>m.name===saved.name&&m.spec_id===saved.spec_id);
      if(valid)select.value=saved.name;
      select.disabled=false;
      fieldsFor(saved);
    }catch(e){if(ticket===loadTicket)hint.textContent=e.message;}
  }
  el("custom-refresh").onclick=()=>{const data=capture();notifyChange();loadRegistry(data);};
  select.onchange=()=>{savedMatcher=null;fieldsFor(null);notifyChange();};
  params.oninput=params.onchange=el("custom-lr").oninput=()=>notifyChange();
  function values(){return {trial:el("trial").checked,methods:checked(),custom:capture()};}
  function restore(saved){
    loadTicket++;listed=false;registry=[];savedMatcher=saved?.custom||null;
    el("custom-lr").value=savedMatcher?.lr_px??1;
    el("trial").checked=!!saved?.trial;
    for(const k of keys)el("try-"+k).checked=(saved?.methods||["asp_bm","asp_mgm","local_mgm"]).includes(k);
  }
  function update(pair,bound){
    const zone=el("zone").value;
    el("trial").disabled=!!bound;
    el("trial-line").hidden=!!bound;
    el("pilot").hidden=!trial();
    el("method-field").hidden=trial();
    el("size-field").hidden=zone==="area";
    el("map-field").hidden=!projected();
    el("custom-box").hidden=!pair||!customUsed();
    if(!el("custom-box").hidden&&!listed)loadRegistry(savedMatcher);
    el("start").textContent=pair&&trial()?"开始试匹配":"开始运行";
    const help={area:"按当前研究区统计。左右窗口每边最多 4096 像元。大区可改选区内样窗。",
      center:"在区内靠近中心的位置取样。小窗只代表局部，请用不同位置复核。",
      flat:"按已绑定地形粗筛平均坡度较小的窗口。",
      steep:"按已绑定地形粗筛平均坡度较大的窗口。",
      dark:"按两景球面粗投影的相对灰度，寻找共同低信号区。低信号未必是阴影。",
      weak:"按球面粗投影估算梯度，寻找至少一景纹理较弱的共区。"};
    el("scout-help").textContent=help[zone]+(zone!=="area"?" 请使用自动定位。":"");
  }
  function options(opts){
    if(trial()){
      const zone=el("zone").value;
      opts.trial={methods:checked(),zone};
      if(!opts.trial.methods.length)throw Error("请至少勾选一种试匹配方法。");
      if(zone!=="area")opts.trial.width_m=Number(el("size-m").value);
    }
    if(projected())opts.map_spacing_m=Number(el("map-m").value);
    if(customUsed()){
      const d=activeMatcher();
      if(!d||d.reason)throw Error(d?.reason||"请在密集匹配中选择命令库程序，或改选 ASP 方法。");
      opts.custom_match=capture();
    }
  }
  function onChange(callback){
    notifyChange=callback;
    for(const item of ["trial","matching","zone","size-m","map-m",...keys.map(k=>"try-"+k)]){
      el(item).addEventListener("change",callback);
      if(["size-m","map-m"].includes(item))el(item).addEventListener("input",callback);
    }
  }
  function appendStats(root,c,detail){
    if(detail?.crosscheck){
      const a=detail.crosscheck;
      root.append(node("p",detail.custom_title+" · 提名 "+fmt(a.proposed)+" · 可往返 "+fmt(a.compared)+
        " · ≤ "+fmt(a.limit_px)+" 像元通过 "+fmt(a.accepted)));
    }
    const lr=c.disparity?.left_right_px;
    const tri=c.intersection_m;
    root.append(node("p","区内直接落点覆盖 "+percent(c.direct_percent)+" · "+fmt(c.points_per_m2)+" 点/投影平方米"));
    root.append(node("p","窗口有效视差保留率 "+percent(c.disparity?.retained_percent)+" · 左右差值均值 "+
      (lr?fmt(lr.mean)+" 像素（"+fmt(lr.count)+" 个可比，"+fmt(lr.above_one_px)+" 个超过 1 像素）":"未知")));
    if(tri)root.append(node("p","区内射线交会误差 · 中位约 "+fmt(tri.median)+" 米 · P95 约 "+fmt(tri.p95)+" 米"));
  }
  function card(run,step){
    const item=node("details",undefined,"trial-detail");
    const t=step.result.trial,site=step.result.site;
    item.append(node("summary",step.label+" · "+(site?"查看范围与依据":t.success?"查看匹配记录":"未取得区内落点")));
    if(run.invalid_steps[step.id])item.append(node("p",run.invalid_steps[step.id],"error"));
    if(site){
      item.append(node("p","月球投影范围（米，西、南、东、北） "+site.extent.join("，")));
      site.windows.forEach((w,i)=>item.append(node("p",(i?"右片":"左片")+" · 零基列、行、宽、高 "+w.join(", "))));
      if(site.score!=null)item.append(node("p","定位采样间距 "+fmt(site.scout_m)+" 米 · 有效样本 "+
        fmt(site.samples)+" · 窗内均值 "+fmt(site.score)+(site.unit==="degree"?"°":"（归一化值）")+"。仅用来选择相对位置。"));
    }else{
      if(t.failure)item.append(node("p",t.failure,"error"));
      if(t.cloud)appendStats(item,t.cloud,t);
      item.append(node("p","本方法用时 "+fmt(t.seconds)+" 秒 · 结束时工作目录 "+size(t.measured_bytes)));
    }
    item.append(node("pre",step.files.map(f=>run.directory+"/"+step.id+"/"+f.name+"\n"+f.sha256).join("\n")));
    return item;
  }
  function compare(run,busy,apply){
    const box=el("compare"),comparison=run.trial_comparison;
    box.hidden=!comparison;
    box.replaceChildren();
    if(!comparison)return;
    const title=k=>k==="custom"&&run.snapshot.matcher?run.snapshot.matcher.title:name(k);
    const rows=run.completed.filter(r=>r.kind==="trial");
    const area=run.completed.find(r=>r.kind==="trial_site")?.result.site;
    const done=rows.length===run.snapshot.options.trial.methods.length;
    const selected=done&&!busy?comparison.method:null;
    const heading=node("h3",!done?"试匹配进度 · "+rows.length+" / "+run.snapshot.options.trial.methods.length:
      !selected?"本次没有可推荐的方法":comparison.eligible>1?"本窗推荐 · "+title(selected):"取得区内落点 · "+title(selected));
    box.append(heading);
    if(area)box.append(node("p","试验区约 "+fmt(area.extent[2]-area.extent[0])+" × "+fmt(area.extent[3]-area.extent[1])+
      " 米 · 实际量测与缺口仅代表该窗口。"));
    if(!rows.length)return;
    const table=node("table"),header=node("tr"),body=node("tbody"),head=node("thead");
    for(const text of ["方法","直接落点覆盖","视差保留率","左右差均值 / px","交会 P95 / m","用时 / s","操作"])header.append(node("th",text));
    head.append(header);table.append(head,body);
    for(const row of rows){
      const t=row.result.trial,c=t.cloud, ok=t.success&&!run.invalid_steps[row.id];
      const tr=node("tr"),control=node("td");
      if(ok&&selected===t.method)tr.className="trial-top";
      tr.append(node("td",title(t.method)));
      if(!ok){
        const reason=node("td",run.invalid_steps[row.id]||t.failure,"error");
        reason.colSpan=5;tr.append(reason);
      }else for(const text of [percent(c.direct_percent),percent(c.disparity.retained_percent),fmt(c.disparity.left_right_px?.mean),fmt(c.intersection_m?.p95),fmt(t.seconds)])tr.append(node("td",text));
      const action=node("button",ok?"采用参数":"单独重试");
      action.disabled=busy||!!Object.keys(run.invalid_steps).length||run.current_revision!==run.revision;
      action.type="button";
      action.addEventListener("click",async()=>{
        action.disabled=true;
        try{await apply(run,t.method,!ok);}catch(e){el("error").textContent=e.message;}
        finally{action.disabled=false;}
      });
      control.append(action);tr.append(control);body.append(tr);
    }
    const wrapper=node("div",undefined,"table-wrap");wrapper.append(table);
    box.append(wrapper);
    if(rows.some(r=>r.result.trial.success&&r.result.trial.cloud.disparity.retained_percent==null))
      box.append(node("p","部分方法没有保留可核对的左片掩膜，视差保留率以 — 标示。","prod-note"));
    if(rows.some(r=>r.result.trial.method==="custom"))
      box.append(node("p","自定义程序的往返差在双向过滤后计算，与 ASP 记录阶段不同，仅展示，未计入共同排序。","prod-note"));
    const metric=comparison.metrics.map(k=>k==="p95"?"射线交会 P95":"左右差均值");
    box.append(node("p","按区内直接落点覆盖名次计两份，"+(metric.length?metric.join("、")+"名次各计一份。":"其余误差缺少共同记录，未参与。")+
      "同分优先覆盖，再看用时。有效视差按各自配准后的左图有效区统计。交会误差不代表高程精度。采用后仍需检查方案。","prod-note"));
  }
  window.trialsUI={name,reference,restore,options,values,update,onChange,card,compare,appendStats};
})();
