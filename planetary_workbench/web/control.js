"use strict";
(() => {
  const el=id=>$("cn-"+id);
  const stages={running:"匹配中",queued:"已排队",failed:"失败",interrupted:"中断",cancelled:"已取消",succeeded:"完成"};
  const active=r=>r&&["queued","running"].includes(r.status);
  const fmt=(n,unit="",digits=2)=>Number.isFinite(n)?n.toLocaleString("zh-CN",{maximumFractionDigits:digits})+unit:"—";
  const row=()=>node("div",undefined,"cn-row");
  const stamp=date=>new Date(date).toLocaleString("zh-CN",{hour12:false});
  const model=type=>({manual:"人工量测",affine:"仿射变换",homography:"单应变换"})[type]||type;
  const fields=[
    ["ratio","近邻比上限",.1,.95,.78,"比值越低，对两个候选特征的区分要求越高。"],
    ["error","几何偏差上限 / 像素",.1,100,4,"按原图像素衡量像对拟合偏差，与相机重投影残差不同。"],
    ["min_pair","每对最少匹配数",4,500,12,"不足时整对剔除。"],
    ["min_views","每点最少影像数",2,64,2,"保留至少在指定景数可见的同名点。"],
    ["cell_limit","每格匹配上限",0,500,20,"按 8 × 8 网格控制点位密度，填 0 不限。"]
  ];
  let task,epoch=0,jobSeq=0,historySeq=0,timer,watchId,handOff,prefix;
  let planReview=null,chosenOrder=[],maxEdges=null,pageTicket=0,searchDelay;
  let runs=[],inputs=[],files=new Map(),chosen=new Set(),page=0,busy=false;
  // The dense stereo recipe follows file IDs. Control links use editable positions
  // and may include bridges or other pairs that are never DEM inputs.
  let demRecipe=null;
  let historyReady=false,readingVersion=false;
  let catalogPending=false,catalogFocus=false,choiceAvailable=false,matchAvailable=false;
  let network=null,baseId=null,pairIndex=0,dual=false,focus=null,excluded=new Set();
  let csvDisplay=false;
  let refs=[],byImage=[],pointMap=new Map(),filtered=[],position=-1;
  let viewers=[],pictures=new Map(),imageRequest=null,frame=0;
  const root=()=>`tasks/${task}/control`;
  const request=(suffix="",body)=>api(root()+suffix,body===undefined?"GET":"POST",body);
  const live=id=>id===epoch&&task===current?.id&&$("workspace").dataset.view==="control-panel";
  const val=(id,value)=>el(id).setAttribute("aria-pressed",String(value));
  const unsaved=()=>!!network&&(!network.version||excluded.size>0||window.measurementUI.changed());
  const leave=()=>!unsaved()||confirm("当前筛选或标记尚未另存。要放弃更改吗？");
  function btn(title,action){
    const b=node("button",title);b.type="button";b.onclick=action;return b;
  }
  function option(title,value){
    const o=node("option",title);o.value=value;return o;
  }
  function message(text="",error=false,field=""){
    el("message").dataset.field=field;
    el("message").hidden=!text;el("message").textContent=text;
    el("message").classList.toggle("error",error);
  }
  function filterFields(id){
    for(const [key,label,min,max,value,help] of fields){
      const l=node("label",label),i=node("input");
      i.type="number";i.id="cn-"+id+"-"+key;i.name=key;i.required=true;
      i.min=min;i.max=max;i.step=min<1?"any":1;i.value=i.defaultValue=value;
      l.title=help;l.append(i);el(id).append(l);
    }
  }
  filterFields("initial");filterFields("thresholds");
  function filters(id){
    return Object.fromEntries(fields.map(([k])=>[k,el(id+"-"+k).valueAsNumber]));
  }
  function restoreFilters(){
    if(!network)return;
    el("reset").textContent=network.version?"还原参数":"返回保存版";
    for(const [key] of fields)el("thresholds-"+key).value=network.filters[key];
    el("thresholds-min_views").max=network.images.length;
  }
  function tab(review){
    const inspect=review&&!!network;
    el("review").hidden=!inspect;el("build").hidden=inspect;
    val("build-tab",!inspect);val("inspect-tab",inspect);
    el("inspect-tab").disabled=!network;
    window.jointUI.showOffer(task,offerHint);
    if(inspect)paint();
  }
  function side(filter){
    el("filter").hidden=!filter;el("points").hidden=filter;
    val("filter-tab",filter);val("points-tab",!filter);
    el("reset").hidden=!filter&&!unsaved();
  }
  function retrySelection(){
    const [id,version]=el("history").value.split("/");
    const run=runs.find(v=>v.id===id);
    const item=run?.versions.find(v=>v.id===version);
    const selected=network?.run_id===id&&network?.version===version;
    const guided=!!(run?.guided||selected&&network?.schedule?.guided);
    const failed=guided&&selected?network.schedule?.pairs.filter(p=>p.planned&&p.failure!=null).length:
      run?.failed_pairs?.length;
    let problem="";
    if(version){
      if(unsaved())problem="请先另存当前修改，再从已保存版本重试。";
      else if(!selected||!item?.sha256)problem="请刷新记录并打开要保留的量测版本。";
      else if(network.stale)problem="原始影像已变化，请重新核查输入。";
    }
    return {id,version,run,item,guided,failed,problem};
  }
  function offerHint(){
    if(busy||readingVersion)return ["正在核对控制网版本…","build-tab"];
    if(!historyReady)return ["控制网记录读取失败，请刷新。","refresh"];
    if(network){
      if(unsaved())return ["请先另存量测或筛选修改，再核对参数。",el("review").hidden?"inspect-tab":"save"];
      if(network.stale)return ["当前版本的原像已变化，请换一个版本或重新构网。","history"];
      const version="已打开量测版本 "+network.version.slice(0,8);
      return el("review").hidden?[version+"，切到「查看与筛选」后点「联合平差」。","inspect-tab"]:
        [version+"，点「联合平差」核对参数。","bundle"];
    }
    if(el("history").value.includes("/"))return ["未能打开所选版本，请刷新或改选其他版本。","refresh"];
    if(runs.some(run=>run.versions.length))return ["请在上方历史记录中选择保存的量测版本。","history"];
    if(runs.some(active))return ["控制网正在构建，完成后再核对参数。","history"];
    if(!inputs.length)return ["暂无控制网。先导入至少 2 景重叠影像，再构网。","add-images"];
    if(el("choices").querySelector("#cn-add-images"))return ["尚无保存版本。请先补充影像，至少需要 2 景可用的重叠影像。","add-images"];
    return ["尚无保存版本。选择影像后构建控制网或导入已有量测。","find"];
  }
  const useTable=()=>!guided()&&!!el("import-file").files[0];
  const camera=image=>/\.cub$/i.test(image.name)&&(!image.space||image.space==="unprojected_cube");
  function pairRoute(){
    const p=network?.pairs[pairIndex];
    const sole=network?.images.length===2&&network.pairs.length===1;
    if(!p||!dual&&!sole)return null;
    const images=[network.images[p.left],network.images[p.right]];
    if(!images.every(camera)||network.summary.ground?.fit||!(p.kept>=30&&p.kept<=6000))return null;
    return {ids:images.map(i=>i.id),sole,label:(p.left+1)+" ＋ "+(p.right+1)};
  }
  function reviewHint(route,demCount){
    if(excluded.size)return "已标记剔除 "+excluded.size+" 个点。另存后重新计算连通性。";
    if(!network.version)return "这是筛选预览。另存为新版本后可导出或平差，原版本保留。";
    if(network.stale)return "来源已变化。可查看历史记录，若使用替换影像请重新构网。";
    if(!network.summary.kept)return "暂无保留匹配。请看质量详情中的剔除原因，或手工新增同名点。";
    if(demCount&&network.images.every(camera)){
      const saved="已保留原 DEM 组合 "+demCount+" 对。";
      return saved+(network.summary.connected?
        "点「联合平差」"+(network.summary.ground?.fit?"核对地控约束，":"，")+"解算后按原组合批量生成 DEM。":
        "请在联合平差前核对分网，原组合的相机须在同一解算组。");
    }
    if(route)return route.sole?"双景平差会带入影像处理，核对定标和相机后再运行。":
      "双景平差仅带入第 "+route.label+" 景。联合平差使用整个控制网。";
    if(!network.images.every(camera))return "本版可查看或导出。相机平差需用未投影、带相机表的 CUB 构网。";
    if(network.summary.ground?.fit)return "本版含外部地控，请在联合平差中核对地控约束。";
    if(dual||network.images.length===2)return "当前像对需保留 30–6,000 个直接匹配点才能带入双景平差。";
    if(!network.summary.connected)return "请在质量详情检查连接，补充同名点或按连通组分别解算。";
    return "多景用联合平差生成相机版本。只处理两景时，在像对检查中选一对。";
  }
  function buttons(){
    window.jointUI.showOffer(task,offerHint);
    const running=runs.find(active);
    const issue=recipeIssue();
    const blocked=busy||!prefix||chosen.size<2||chosen.size>64||!!issue;
    if(!busy&&issue)el("build-note").textContent=issue;
    el("template").disabled=busy||chosen.size<2||chosen.size>64;
    el("template").textContent=chosen.size>=2?"下载量测模板 · "+chosen.size+" 景":"选满 2 景后可下载量测模板";
    el("import").disabled=blocked||!!running;
    el("plan").disabled=blocked||tooManyPairs()||useTable();
    el("start").disabled=el("plan").disabled||!!running||!!planReview?.empty;
    el("preflight").disabled=busy||!!running||chosen.size<2||chosen.size>64;
    const {run:source,version,guided,failed,problem}=retrySelection();
    const retry=el("retry");
    retry.hidden=!source||active(source)||!(version?failed:source.resumable);
    retry.textContent=!version?"断点续算":"继承本版 · 重试 "+failed+" 对";
    retry.title=problem||(version?"保留本版量测、锁定和用途，另建控制网且只重试仍失败的像对。"+(guided?"":"须有完整的原 SIFT 特征断点。"):"");
    retry.disabled=busy||!!running;
    el("history").disabled=busy||!runs.length;
    el("history").hidden=!runs.length;
    const watching=running&&el("history").value===running.id;
    el("watch").hidden=!running||!!watching;
    el("watch").disabled=busy;
    el("cancel").hidden=!watching;
    for(const key of ["refresh","cancel","apply","json","csv","save","adjust","reset","import-clear"])el(key).disabled=busy;
    if(!network)return;
    const saved=network.version&&!excluded.size;
    if(el("impact"))el("impact").disabled=busy||!saved;
    el("new").disabled=el("edits").disabled=busy||!saved||network.stale;
    el("json").disabled=el("csv").disabled=busy||!saved;
    el("json").hidden=el("csv").hidden=!saved;
    el("save").hidden=!!saved;
    el("reset").hidden=!!saved&&el("filter").hidden;
    el("reset").textContent=excluded.size?"撤销全部标记":network.version?"还原参数":"返回保存版";
    el("save").disabled=busy||!!saved;
    el("apply").disabled=busy||!!excluded.size;
    el("apply").title=excluded.size?"先另存或取消手动剔除标记":"修改阈值后可再次筛选";
    el("replay").hidden=!network.schedule?.guided||!saved;
    el("replay").disabled=busy||!saved;
    el("replay").title=saved?"用已有联合解回读本版本调参组，不启动平差":"先另存量测版本";
    el("bundle").disabled=busy||!saved;
    el("bundle").hidden=!saved;
    el("bundle").textContent=network.stale?"查看平差记录":"联合平差";
    el("bundle").title=!saved?"先另存量测版本":network.stale?"来源有变化，可查看历史记录":"用此版本的原像量测求解，或查看历史相机解";
    el("pair").disabled=!network.pairs.length;
    el("filter-tab").hidden=network.schedule?.mode==="import"||!!network.schedule?.guided;
    const route=saved&&!network.stale&&pairRoute();
    const demCount=runs.find(run=>run.id===network.run_id)?.dem_pair_count;
    el("adjust").hidden=!route;
    el("adjust").disabled=busy||!route;
    el("adjust").title="将本版直接量测和两景 CUB 带入影像处理，不会自动运行";
    el("adjust").classList.toggle("primary",!!route?.sole&&!demCount);
    el("bundle").classList.toggle("primary",!!saved&&(!route?.sole||!!demCount)&&!network.stale&&
      !!network.summary.kept&&network.images.every(camera));
    el("note").textContent=reviewHint(route,demCount);
  }
  function setBusy(value){
    busy=value;buttons();
    for(const id of ["setup","filter"])for(const input of el(id).querySelectorAll("input,select"))input.disabled=value;
    // 影像列表在参数表单之外。预览和提交期间也要固定所选影像及其顺序。
    for(const input of el("choices").querySelectorAll("input"))input.disabled=value||!files.get(input.value)?.eligible;
    const add=el("add-images");
    if(add)add.disabled=value;
    for(const button of el("chosen").querySelectorAll("button"))button.disabled=value;
    for(const button of el("guide").querySelectorAll("button"))button.disabled=value;
    el("all").disabled=value||!matchAvailable;
    el("conditions").disabled=value||!choiceAvailable;
    el("clear").disabled=value||!chosen.size;
    el("ground-remove").disabled=value;
    groundFields();
    if(!busy&&catalogPending)catalogAdded(task);
    else if(!busy&&catalogFocus)focusCatalog(task);
  }
  function markedInputs(){
    return inputs.filter(f=>guided()?ground.ids.includes(f.id):f.selected);
  }
  function markedButton(){
    const marked=markedInputs(),count=marked.filter(f=>f.eligible).length;
    const button=el("selected");
    button.hidden=!inputs.length||!marked.length;
    button.disabled=busy||!count||count>64;
    button.textContent=guided()?"载入本次全部相机":"载入本地勾选"+(count?" "+count+" 景":"");
    button.title=count>64?"已超过 64 景，请按条件选择或手动勾选":
      !count?"本地输入中没有已勾选的可用影像":"替换当前构网选择，保留本地输入的勾选";
  }
  // Connections are undirected. Keep the first entry's order and orientation
  // for the user, and never rewrite the field while the user is typing.
  const linkKey=(a,b)=>Math.min(a,b)+"-"+Math.max(a,b);
  function readLinks(text=el("direct").value,size=chosen.size){
    const rows=[],keys=new Set();
    let error="",duplicates=0;
    const words=text.replace(/[０-９]/g,c=>String(c.charCodeAt(0)-0xff10))
      .replace(/\s+/g," ").replace(/ ?[-‐‑‒–—−－+＋] ?/g,"-").split(/[,，、;； ]+/);
    for(const word of words){
      if(!word)continue;
      const match=/^(\d+)-(\d+)$/.exec(word);
      const a=Number(match?.[1])-1,b=Number(match?.[2])-1;
      const reason=!match?"请用短横线连接两个序号，例如 1-3, 2-4。":
        a===b?"两端不能是同一景，请使用两个不同的序号。":
        Math.min(a,b)<0||Math.max(a,b)>=size?
          (size<2?"请先选至少 2 景影像。":"影像序号应在 1 到 "+size+" 之间。"):"";
      if(reason){
        error||="「"+word.slice(0,24)+"」"+reason;
        rows.push({word});
        continue;
      }
      const key=linkKey(a,b);
      if(keys.has(key)){duplicates++;continue;}
      keys.add(key);
      rows.push({word:(a+1)+"-"+(b+1),key,pair:[a,b]});
    }
    if(!error&&maxEdges&&keys.size>maxEdges)error="手动像对最多 "+maxEdges+" 条。";
    return {rows,keys,count:keys.size,duplicates,error};
  }
  function linkError(links){
    if(el("mode").value==="all")return "";
    return links.error||(!links.count&&el("mode").value==="manual"?"请至少指定一对影像，例如 1-2。":"");
  }
  function updateOrder(){
    const ids=[...chosen],appendOnly=chosenOrder.every((id,i)=>ids[i]===id);
    if(appendOnly&&ids.length===chosenOrder.length)return;
    planReview=null;
    if(el("message").dataset.field==="links")message();
    const note=el("link-update");
    note.hidden=true;
    // The typed indices are positions. After a removal, retain only the same two image IDs.
    if(!appendOnly&&el("direct").value){
      const links=readLinks(el("direct").value,chosenOrder.length);
      const positions=new Map(ids.map((v,i)=>[v,i+1])),kept=[];
      let removed=0;
      for(const {word,pair} of links.rows){
        if(!pair){kept.push(word);continue;}
        const [a,b]=pair.map(i=>positions.get(chosenOrder[i]));
        if(a&&b&&a!==b)kept.push(a+"-"+b);
        else removed++;
      }
      el("direct").value=kept.join(", ");
      if(ids.length&&kept.join(",")!==links.rows.map(r=>r.word).join(",")){
        note.textContent="已按新序号保留 "+(links.count-removed)+" 对"+(removed?"，移除 "+removed+" 条失效连接":"")+"。";
        note.hidden=false;
      }
    }
    chosenOrder=ids;
  }
  const pairCount=()=>chosen.size*(chosen.size-1)/2;
  const tooManyPairs=()=>el("mode").value==="all"&&maxEdges&&pairCount()>maxEdges;
  const hasMatchTable=()=>!!guided()&&!!el("ground-file").files?.length;
  const usesNeighbors=mode=>mode==="auto"||mode==="bypass"||mode==="overlap"&&!guided();
  function planning(){
    const mode=el("mode").value,manual=mode==="manual",all=mode==="all";
    const links=readLinks(),error=linkError(links),withTable=hasMatchTable();
    const over=tooManyPairs()?pairCount()+" 对超过上限 "+maxEdges+" 对，请改用「优先重叠」或减少影像。":"";
    el("mode").setCustomValidity(over);
    el("mode-note").textContent=over||{
      auto:guided()?"按拟合区的共同纹理和邻近纹理优先尝试。":"优先匹配重叠区，足迹未知时尝试相邻序号。",
      overlap:guided()?"有共同采样的像对全部加入，另保留指定像对。":"自动只补已知共区的像对。手动指定或选片带入的像对仍会尝试。",
      bypass:"为只有一条连接的部分尝试补充路径，减少单对失败的影响。",
      manual:withTable?"下方至少指定一对，匹配表中的像对也会尝试。":"只尝试下方指定的像对。",
      all:"逐一尝试全部 "+pairCount()+" 对，不单独设置优先连接。影像越多，匹配耗时越长。"
    }[mode];
    el("mode-note").className=over?"error":"muted";
    const importing=useTable(),ready=chosen.size>=2;
    el("strategy").hidden=!ready||importing;
    if(error&&ready&&!importing)el("links").open=true;
    if(over||error||el("links").open&&!all&&links.count)el("strategy").open=true;
    const modeName=mode==="auto"&&links.count?"自动":el("mode").selectedOptions?.[0]?.textContent||"优先重叠";
    el("strategy-state").textContent=modeName+
      (all?" · 共 "+pairCount()+" 对":error?" · 请检查连接":links.count?" · "+(manual?"":"优先 ")+links.count+" 对":"")+
      (withTable&&!all?" · 含匹配表":"");
    el("preflight").title=all?"查看相机推荐，保持全部组合":manual?"将相机推荐加入手动指定的像对":"按所选影像内嵌相机预估同源像对，加入优先匹配列表";
    const neighborLimit=usesNeighbors(mode);
    el("neighbors").closest("label").hidden=!neighborLimit;
    el("neighbors").disabled=busy||!neighborLimit;
    el("neighbors").placeholder=guided()||chosen.size>12?"自动 · 6":"自动 · 不限";
    el("links").hidden=all;
    el("direct").disabled=busy||all;
    el("direct").setCustomValidity(error);
    el("link-count").textContent=links.count?links.count+" 对":links.error?"待修正":manual?"必填":"可选";
    el("link-info").textContent=error||(links.duplicates?"重复或反向填写的像对只计一次。":"")+
      (manual?(withTable?"与匹配表合并去重，不另补像对。":"只匹配指定的像对，不自动补充。"):"指定像对优先列入计划，已知无共区的像对也可补试。");
    el("link-info").className=error?"error":"muted";
    el("matching-state").textContent=(el("model").value==="affine"?"仿射":"单应")+" · "+
      (el("features").value||"—")+" 特征 · "+(el("tolerance").value||"—")+" px";
    el("environment").hidden=!!prefix||!inputs.length;
    el("import-box").hidden=!!guided()||!ready&&!importing;
    el("import").hidden=el("import-clear").hidden=!importing;
    el("settings").hidden=importing;
    if(importing)el("import-box").open=true;
    const preview=chosen.size>12&&!planReview;
    el("plan").hidden=preview||importing||!ready||!prefix;
    el("start").hidden=importing||!inputs.length;
    el("start").textContent=preview?"先预览匹配范围":guided()?"匹配并反投到原图":"匹配并构建控制网";
    if(importing)el("build-note").textContent="使用 "+el("import-file").files[0].name+"，跳过自动匹配。";
    else if(!ready||!prefix)el("build-note").textContent="";
  }
  el("configure").onclick=()=>$("environment").click();
  async function action(work,field=""){
    if(busy)return;
    const ticket=epoch;
    setBusy(true);message();
    try{await work(()=>live(ticket));}
    catch(error){if(live(ticket))message(error.message,true,field);}
    finally{if(live(ticket))setBusy(false);}
  }

  function recipeIssue(requireChosen=true){
    if(!demRecipe)return "";
    const {files:refs,pairs}=demRecipe;
    const invalid="原 DEM 组合不完整，请重新带入或解除组合。";
    if(!Array.isArray(refs)||refs.length<2||refs.length>64||!Array.isArray(pairs)||!pairs.length||pairs.length>128)
      return invalid;
    const ids=new Set(refs.map(f=>f?.id));
    if(ids.size!==refs.length||pairs.some(p=>!p||!ids.has(p.left)||!ids.has(p.right)||p.left===p.right))return invalid;
    for(const file of refs){
      const current=files.get(file?.id);
      if(!current?.eligible||current.path!==file.path||current.size!==file.size||
        typeof file.mtime_ns!=="string"||file.mtime_ns!==current.mtime_ns)
        return "原 DEM 组合的影像已变化或不可用，请重新带入或解除组合。";
    }
    const missing=refs.filter(f=>!chosen.has(f.id));
    if(requireChosen&&missing.length)return "原 DEM 组合还缺 "+missing.length+" 景，请补回或解除组合。";
    if([...chosen].some(id=>!files.has(id)||!camera(files.get(id))))
      return "联合平差需使用已初始化的原幅 CUB。请移除其他格式的影像或解除组合。";
    return "";
  }
  function recipeBody(){
    const issue=recipeIssue();
    if(issue)throw Error(issue);
    return demRecipe?{dem_recipe:demRecipe}:{};
  }
  function recipeLinks(){
    const positions=new Map([...chosen].map((id,i)=>[id,i+1]));
    return demRecipe.pairs.map(p=>positions.get(p.left)+"-"+positions.get(p.right));
  }
  function showRecipe(){
    const guide=el("guide"),issue=recipeIssue(),recipe=demRecipe;
    guide.replaceChildren();
    if(!recipe){
      guide.textContent=!inputs.length?"从重叠影像中找出同一地物的位置，保留原始影像。":
        !chosen.size?"勾选 2–64 景有重叠的影像。这里的选择不改变本地勾选。":
        chosen.size===1?"再选 1 景有重叠的影像。":"";
      return;
    }
    const spares=!issue&&recipe.pairs.filter(p=>p.backup_for!=null).length;
    const details=issue||("已带入原 DEM 组合 "+recipe.pairs.length+" 对"+(spares?"（含备用 "+spares+" 对）":"")+
      " · "+recipe.files.length+" 景。新增连接只用于构网。构网后点「联合平差」，沿用原组合批量生成 DEM。");
    const release=btn("解除组合",()=>{
      if(busy||demRecipe!==recipe||!confirm("解除本次构网的 DEM 组合？保留已选影像与构网连接，已保存的运行不受影响。"))return;
      demRecipe=null;planReview=null;showChosen();
      message("已解除原 DEM 组合，构网选择和连接保留。");
    });
    release.id="cn-dem-release";release.disabled=busy;
    guide.append(node("span",details,issue?"warning":"")," ");
    if(issue&&!recipeIssue(false)){
      const restore=btn("补回组合影像",()=>{
        if(busy||demRecipe!==recipe||recipeIssue(false))return;
        const restored=available([...chosen,...recipe.files.map(file=>file.id)]);
        if(restored.size>64)return message("补回后超过 64 景，请先移除多余的构网影像。",true);
        chosen=restored;showChosen();
        if(!recipeIssue())receiveLinks(recipeLinks(),true);
      });
      restore.id="cn-dem-restore";restore.disabled=busy;guide.append(restore," ");
    }
    guide.append(release);
  }
  function showChosen(){
    craterForm.sync(busy||!guided());
    updateOrder();planning();
    for(const i of el("choices").querySelectorAll("input"))i.checked=chosen.has(i.value);
    el("ready").textContent=chosen.size?"已选 "+chosen.size+" / 64 景":"自动匹配";
    showRecipe();
    el("clear").hidden=!chosen.size;
    el("chosen").replaceChildren();
    for(const id of chosen){
      const file=files.get(id),r=row(),title=node("span",(el("chosen").childElementCount+1)+" · "+file.name);title.title=file.path;
      const remove=btn("移除",()=>{if(!busy){chosen.delete(id);showChosen();}});
      remove.disabled=busy;
      r.append(title,remove);el("chosen").append(r);
    }
    const ancestry=new Set(),related=[];
    for(const id of chosen){
      const file=files.get(id),sources=[id,...(file.source_ids||[])];
      if(sources.some(key=>ancestry.has(key)))related.push(file.name);
      for(const key of sources)ancestry.add(key);
    }
    if(related.length)el("chosen").append(node("p","同源提醒 · "+related.slice(0,3).join("、")+" 与前面影像有共同来源。可用于配准验证，不能当作独立观测。","error"));
    el("initial-min_views").max=Math.max(2,chosen.size);
    el("clear").disabled=busy||!chosen.size;
    if(!useTable())el("build-note").textContent=chosen.size>=2&&prefix&&!tooManyPairs()?
      (chosen.size===2?"仅此一对。匹配后可检查同名点分布。":"共 "+fmt(pairCount())+" 种组合，预览可核对计划尝试的像对。"):"";
    buttons();
  }
  function choices(){
    const query=el("find").value.trim().toLowerCase(),limit=60;
    const pool=inputs.filter(f=>!guided()||ground.ids.includes(f.id));
    const items=pool.filter(f=>[f.name,f.path,f.product].join(" ").toLowerCase().includes(query));
    el("find").hidden=el("all").parentElement.hidden=!pool.length;
    el("count").parentElement.hidden=!pool.length;
    el("prev-page").hidden=el("next-page").hidden=items.length<=limit;
    const apply=ids=>{chosen=new Set(ids);showChosen();message("已选 "+chosen.size+" 景，未改变本地输入勾选。");};
    const count=items.filter(f=>f.eligible).length;
    matchAvailable=count>0;
    el("all").textContent=(query?"选中筛选结果":"全选可用")+(count?" "+fmt(count)+" 景":"");
    el("all").disabled=busy||!matchAvailable;
    el("all").onclick=()=>{
      if(busy)return;
      try{apply(window.imagePicker.combine(chosen,items.filter(f=>f.eligible).map(f=>f.id),"add",64));}
      catch(e){message(e.message,true);}
    };
    const usable=pool.filter(f=>f.eligible);
    choiceAvailable=usable.length>0;
    el("conditions").disabled=busy||!choiceAvailable;
    el("conditions").onclick=()=>{
      if(busy)return;
      const source=inputs;
      window.imagePicker.inputs({title:"按条件选择控制网影像",items:usable,
        query:el("find").value,chosen,max:64,valid:()=>source===inputs&&!busy,change:apply});
    };
    const list=el("choices");list.replaceChildren();
    for(const file of items.slice(page*limit,(page+1)*limit)){
      const label=node("label"),box=node("input"),text=node("span");
      box.type="checkbox";box.value=file.id;box.disabled=busy||!file.eligible;box.checked=chosen.has(file.id);
      box.onchange=()=>{
        if(busy||!file.eligible){box.checked=chosen.has(file.id);return;}
        if(box.checked&&chosen.size>=64){box.checked=false;message("最多添加 64 景影像，请先移除不需要的影像。",true);return;}
        if(box.checked)chosen.add(file.id);else chosen.delete(file.id);
        message();showChosen();
      };
      label.title=file.path;
      text.append(node("strong",file.name),node("small",file.reason||file.path));
      label.append(box,text);
      if(file.selected)label.append(node("em","本地已勾选"));
      list.append(label);
    }
    if(!inputs.length||!guided()&&!query&&usable.length<2){
      const empty=inputs.length?row():node("div",undefined,"cn-empty");
      const add=btn(inputs.length?"补充影像 / 目录":"导入影像 / 目录",()=>$("catalog-import").click());
      add.id="cn-add-images";add.classList.add("primary");add.disabled=busy;
      if(inputs.length)empty.append(node("p","可用 "+usable.length+" 景，构网至少需要 2 景重叠影像。","muted"));
      else empty.append(node("strong","还没有任务影像"),node("p","导入至少 2 景有重叠的影像，然后在这里勾选。原文件保留在原位置。","muted"));
      empty.append(add);list.prepend(empty);
    }else if(!items.length){
      list.append(node("p",pool.length?"未找到匹配的影像。":"本次相机已不可用，请核对原正射运行。","muted"));
      if(pool.length)list.append(btn("清除搜索",()=>{el("find").value="";page=0;choices();el("find").focus();}));
    }
    el("count").textContent=fmt(items.length)+" 个文件"+(items.length>limit?" · 第 "+(page+1)+" / "+Math.ceil(items.length/limit)+" 页":"");
    el("prev-page").disabled=!page;el("next-page").disabled=(page+1)*limit>=items.length;
    list.scrollTop=0;
  }
  el("find").oninput=()=>{page=0;choices();};
  el("prev-page").onclick=()=>{page--;choices();};
  el("next-page").onclick=()=>{page++;choices();};
  el("clear").onclick=()=>{if(!busy){chosen.clear();showChosen();message();}};
  el("selected").onclick=()=>{
    if(busy)return;
    const selected=markedInputs(),valid=selected.filter(f=>f.eligible);
    if(!inputs.length){message("当前任务没有影像，请先到「本地输入」导入影像并勾选。",true);return;}
    if(!valid.length||valid.length>64){message(!valid.length?"请在本地输入中勾选可用影像。":"已勾选 "+valid.length+" 景可用影像，请手动选择其中 2–64 景。",true);return;}
    chosen=new Set(valid.map(f=>f.id));showChosen();
    message(selected.length>valid.length?"已跳过 "+(selected.length-valid.length)+" 个不可用文件。":"");
  };
  function appendLinks(incoming){
    if(incoming.error)return {error:incoming.error};
    const before=readLinks();
    if(before.error)return {error:before.error};
    const extra=incoming.rows.filter(r=>!before.keys.has(r.key));
    const count=before.count+extra.length;
    if(maxEdges&&count>maxEdges)return {error:`合并后共 ${count} 对，超过上限 ${maxEdges} 对。请减少指定像对后再试。`};
    if(extra.length){
      const hadPreview=!!planReview;
      el("direct").value=[...before.rows,...extra].map(r=>r.word).join(", ");
      el("link-update").hidden=true;
      planReview=null;
      planning();buttons();
      if(hadPreview&&!useTable()&&prefix)el("build-note").textContent="指定像对已改变，请重新预览匹配范围。";
    }
    return {added:extra.length,count};
  }
  function receiveLinks(links,first=false){
    const mode=el("mode").value,manual=mode==="manual";
    const raw=links.join(", "),incoming=readLinks(raw);
    const start=first?`已带入 ${chosen.size} 景`:`已保存相机估算，保留 ${chosen.size} 景`;
    if(incoming.error||!incoming.count){
      const showDraft=first&&mode!=="all"&&!el("direct").value;
      if(showDraft)el("direct").value=raw;
      planning();
      message(start+"。"+(incoming.error||"未收到可用的像对。")+(showDraft?"请核对像对序号。":"推荐未合并，原有连接未改变。"),true,"links");
      return;
    }
    if(mode==="all"){
      const over=tooManyPairs();
      const info=over?"「全部组合」"+el("mode-note").textContent:
        `「全部组合」共 ${pairCount()} 对，已包含推荐的 ${incoming.count} 对，不单独设置优先连接。连通性以实际匹配为准。`;
      message(start+"。"+info,!!over,"links");
      return;
    }
    const {added,count,error}=appendLinks(incoming);
    if(error){
      planning();
      message(start+"。未合并推荐像对，原有连接已保留。"+error,true,"links");
      return;
    }
    const kind=manual?"指定":"优先";
    const summary=!added?`推荐的 ${incoming.count} 对均已包含，仍${kind} ${count} 对`:
      first&&added===count?`${kind} ${count} 对`:`新增 ${added} 对，共${kind} ${count} 对`;
    const scope=manual?(hasMatchTable()?"与匹配表中的像对合并去重。":"仅尝试指定像对。"):count===pairCount()?"已包含全部组合，无需自动补充。":
      mode==="overlap"?(guided()?"补入全部有共同采样的像对。":"自动只补已知共区的像对。"):
      mode==="bypass"?"系统可补充重叠像对和绕行连接。":"系统可按当前规则自动补充像对。";
    const next=useTable()?"当前使用量测表，移除后可预览匹配范围。":!prefix?"请先配置匹配环境。":
      scope+`点「${el("plan").hidden?"先预览匹配范围":"预览匹配范围"}」核对计划，连通性以实际匹配为准。`;
    message(start+" · "+summary+"。"+next,false,"links");
  }
  el("preflight").onclick=()=>action(async valid=>{
    const ids=[...chosen];
    await window.cameraReview.initial(ids,({ids:reviewed=ids,links})=>{
      if(!valid()||JSON.stringify(ids)!==JSON.stringify([...chosen])||JSON.stringify(ids)!==JSON.stringify(reviewed))
        throw Error("控制网输入或顺序已变化，请重新复核。");
      receiveLinks(links);
    });
  });
  el("settings-scroll").addEventListener("focusin",e=>{
    const field=e.target.closest("label")||e.target;
    field.scrollIntoView({block:"nearest",inline:"nearest"});
  });
  el("setup").addEventListener("invalid",e=>{
    for(let d=e.target.closest("details");d;d=d.parentElement.closest("details"))d.open=true;
  },true);
  let ground=null;
  const guided=()=>ground&&el("guided").checked;
  // 搜索和分页只改变显示。地形辅助的相机范围则对所有入口生效。
  const available=ids=>new Set(ids.filter(id=>files.get(id)?.eligible&&(!guided()||ground.ids.includes(id))));
  const craterForm=window.createGroundCraters({
    request,changed:()=>{
      planReview=null;
      if(el("message").textContent.includes("勾选确认"))message();
    },
    context:()=>ground?{...ground,task,ids:[...chosen],allIds:ground.ids}:null,
    prepare:async(items,ctx,valid,status)=>{
      const ids=[];
      for(const r of items){
        if(!valid())return;
        status("正在核验并登记正射图 "+(ids.length+1)+" / "+items.length+"…");
        const out=await api(`tasks/${ctx.task}/production/${ctx.run}/${r.step}/register`,"POST",{});
        if(!out.product_id||out.errors.length)throw Error(out.errors.join("，")||"正射图未登记");
        ids.push(out.product_id);
      }
      if(!valid())return;
      status("已登记 "+ids.length+" 景正射图。请在命令库预览后运行。");
      window.commandsUI.detectOrthos(ids,{task:ctx.task,ids:ctx.ids,run:ctx.run,version:ctx.version,
        allIds:ctx.allIds,saved:ctx.saved,matchFile:el("ground-file").files[0],direct:el("direct").value,demRecipe,
        mode:el("mode").value,neighbors:el("neighbors").value});
    }
  });
  const groundParams=[
    ["features","每窗特征上限",2200,500,6000,1],["maximum","每对拟合上限",300,8,1000,1],
    ["spacing","点间距 / px",32,8,256,1],["ratio","近邻比",.8,.3,.95],
    ["peak_gap","主次峰差",.085,.005,.8],["consistency","纹理往返 / px",.9,.05,3],
    ["residual","平移残差 / px",2.5,.1,25],["drift","窗间平移差 / px",8,.1,64],
    ["block","留出格宽 / px",512,256,2048,1],["seed","分组偏移",0,0,1000000,1],
    ["roundtrip_px","原像往返 / px",.25,.001,1],["ground_px","地面往返 / 正射 px",.5,.01,2]];
  for(const [key,title,value,min,max,step="any"] of groundParams){
    const label=node("label",title),input=node("input");
    Object.assign(input,{id:"cn-ground-"+key,type:"number",defaultValue:String(value),min,max,step,required:true});
    label.append(input);el("ground-params").append(label);
  }
  function splitHint(){
    const stride=Number(el("ground-stride").value),choice=el("ground-holdout").value;
    el("ground-holdout-row").hidden=!stride;
    const note=el("ground-split");
    note.className=stride?"muted":"warning";
    note.textContent=!stride?"未留出空间格。仅有拟合数据，无法做相对检验。":
      (choice==="both"?"预留格分给调参和终检，预计各占全部空间格约 "+(50/stride).toFixed(1)+"%。小范围可能缺组。":
        choice==="tune"?"预留格只用于调参对比。需要最终检验时，请另用未参与调参的区域。":
        "只保留终检样本，检验后再改参数需另留未使用的区域。")+"同一位置在所有像对中用途固定。";
  }
  el("ground-holdout").onchange=el("ground-stride").onchange=()=>{splitHint();planReview=null;};
  let layout=null;
  const splitKeys=["stride","holdout","block","seed"];
  function resetLayout(){
    layout=null;
    el("layout-info").className="muted";
    el("layout-info").textContent="可沿用相同研究区的地面格宽和分组参数。仅核对几何分区，不读取终检量测。";
    el("layout-apply").hidden=true;
  }
  function layoutChoices(){
    const select=el("layout-network"),value=select.value;
    const usable=runs.filter(r=>r.guided&&r.status==="succeeded"&&r.versions.length);
    el("layout").hidden=!ground||!usable.length;
    select.replaceChildren(...usable.map(r=>option(stamp(r.created_at)+" · "+r.inputs.length+" 景 · "+r.id.slice(0,8),r.id)));
    if(usable.some(r=>r.id===value))select.value=value;
    if(!ground||layout?.network!==select.value||layout?.production!==ground.run)resetLayout();
  }
  el("layout-network").onchange=resetLayout;
  for(const k of splitKeys)el("ground-"+k).addEventListener("input",resetLayout);
  el("layout-check").onclick=()=>action(async valid=>{
    resetLayout();
    const old=el("layout-network").value,run=ground.run,info=el("layout-info");
    info.textContent="核对研究区与正射投影…";
    try{
      const r=await request("/partition",{network:old,production:run});
      if(!valid()||!guided()||run!==ground.run||old!==el("layout-network").value)return;
      layout=r;
      const t=r.options,c=r.cells;
      info.className=r.aligned?"muted":"warning";
      info.textContent=`原格宽 ${r.old_px} px × ${fmt(r.old_resolution," m")}。本次 ${t.block} px × ${fmt(r.resolution," m")}，每格 ${fmt(r.block_m," m")}。拟合 ${c.fit} 格 · 调参 ${c.tune} 格 · 终检 ${c.check} 格。`+
        (r.aligned?"分区原点一致。":"分区原点偏移 X "+fmt(r.shift_m[0]," m",4)+"、Y "+fmt(r.shift_m[1]," m",4)+"。仅用于调参，跨网对照还需排除分组边界和原拟合点。")+
        "换算后请重新核对方案，原网量测和相机保持不变。";
      el("layout-apply").hidden=false;
    }catch(e){if(valid()){info.textContent=e.message;info.className="warning";}}
  });
  el("layout-apply").onclick=()=>{
    if(!layout||!guided()||busy||layout.production!==ground.run||layout.network!==el("layout-network").value)return;
    const values=layout.options,stride=el("ground-stride");
    if(![...stride.options].some(o=>o.value===String(values.stride)))
      stride.add(option("每 "+values.stride+" 格留一格",String(values.stride)));
    for(const k of splitKeys)el("ground-"+k).value=values[k];
    splitHint();planReview=null;
    el("layout-apply").hidden=true;
    el("layout-info").textContent="已采用换算值。"+el("layout-info").textContent;
    el("build-note").textContent="空间分组设置已改变，请重新预览像对。";
  };
  const groundMethods={rootsift:"RootSIFT",phase:"相位相关",kaze:"KAZE",gradient:"方向梯度"};
  el("gradient").onchange=()=>{planReview=null;groundFields();};
  function groundFields(){
    splitHint();
    const enabled=!!guided();
    el("guided-box").hidden=!ground;
    markedButton();
    el("ground-fields").hidden=!enabled;
    el("layout-check").disabled=el("layout-apply").disabled=!enabled||busy;
    el("normal").hidden=enabled;
    el("ground-info").textContent=ground?`正射版本 ${ground.run.slice(0,8)}。仅选择同次运行的相机。各景独立量测，再用实际地形反投原图。留出格仅用于相对检验。`:"";
    for(const id of ["ground-fields","normal"]){
      for(const input of el(id).querySelectorAll("input,select"))input.disabled=busy||el(id).hidden;
    }
    const gradient=enabled&&el("gradient").checked;
    el("gradient-fields").hidden=!gradient;
    el("gradient-search").disabled=busy||!gradient;
    el("gradient").setAttribute("aria-expanded",String(gradient));
    planning();
    craterForm.sync(busy||!enabled);
  }
  el("ground-parallel").onchange=()=>{
    planReview=null;
    el("parallel-note").hidden=el("ground-parallel").value==="1";
  };
  el("ground-remove").onclick=()=>{
    const file=el("ground-file");
    if(!file.files?.length)return;
    file.value="";file.onchange?.();
    planReview=null;planning();buttons();
    el("build-note").textContent="已移除匹配表，构建前可重新预览。";
    if(el("message").dataset.field==="links")message();
  };
  el("guided").onchange=()=>{
    planReview=null;page=0;groundFields();
    if(guided()){
      const original=chosen.size;
      chosen=available([...chosen]);
      if(chosen.size<original)message("地形辅助模式只使用同一次正射的相机，已移出其他文件。");
    }
    choices();showChosen();
  };
  el("ground-more").addEventListener("invalid",()=>el("ground-more").open=true,true);
  async function buildBody(){
    const mode=el("mode").value,links=readLinks(),error=linkError(links);
    if(error)throw Error(error);
    const connections={mode,links:mode==="all"?[]:links.rows.map(r=>r.pair)};
    if(usesNeighbors(mode)&&el("neighbors").value)connections.neighbors=el("neighbors").valueAsNumber;
    if(guided()){
      const file=el("ground-file").files[0];
      if(file&&(!file.size||file.size>3*1024**2))throw Error("请选择非空、3 MiB 以内的匹配表。");
      const opts={methods:Object.keys(groundMethods).filter(k=>el(k).checked),stride:Number(el("ground-stride").value),
        holdout:el("ground-holdout").value};
      if(opts.methods.includes("gradient"))opts.gradient_search=el("gradient-search").valueAsNumber;
      for(const k of ["search","correlation","minimum",...groundParams.map(p=>p[0])])opts[k]=el("ground-"+k).valueAsNumber;
      const run=ground.run,ids=[...chosen];
      const hints=file?new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer()):"";
      const detections=await craterForm.read();
      return {ids,connections,...recipeBody(),guided:{run,hints,options:opts,detections,parallel:Number(el("ground-parallel").value)}};
    }
    return {ids:[...chosen],options:{features:el("features").valueAsNumber,model:el("model").value,
      tolerance:el("tolerance").valueAsNumber},filters:filters("initial"),connections,...recipeBody()};
  }
  function startWatch(run){
    dropNetwork();watchId=run.id;tab(false);listRuns([run,...runs.filter(r=>r.id!==run.id)],run.id);
  }
  function showPlan(schedule,networkData,onAdded){
    const box=node("div"),s=schedule;
    const why={import:"导入量测",unknown:"足迹待核验",texture:"共同纹理",overlap:"足迹相交",disjoint:"无共区",not_requested:"手动范围外",manual:"指定像对",all:"全部组合"};
    const source=networkData?networkData.images:[...chosen].map(k=>files.get(k));
    const seen=new Map((networkData?.pairs||[]).map(p=>[p.left+"-"+p.right,p]));
    const stereo=new Map();
    if(!networkData&&demRecipe){
      const order=new Map(source.map((f,i)=>[f.id,i]));
      demRecipe.pairs.forEach(({left,right,backup_for},i)=>{
        stereo.set(linkKey(order.get(left),order.get(right)),(backup_for==null?"主对 ":"备用 ")+(i+1));
      });
      const planned=s.pairs.filter(p=>p.planned&&stereo.has(linkKey(p.left,p.right))).length;
      box.append(node("p",`原 DEM 组合 ${stereo.size} 对，本次计划直接匹配其中 ${planned} 对。其他连接只用于构网。`,
        planned<stereo.size?"warning":"muted"));
    }
    if(s.guided){
      const g=s.guided;
      why.texture=g.support?"拟合区有共同纹理":"正射共同有值";why.unknown="采样待核验";
      why.interior="窗口内有值";why.nearby="纹理邻近";
      if(g.hints>0)box.append(node("p","匹配表中的像对已与指定像对合并去重。实际连接要等匹配完成后确认。","muted"));
      box.append(node("p",`地形辅助 · ${g.resolution_m} 米/像素 · ${s.count} 对 · 每对最多拟合 ${s.max_matches} 点 · 外部配对表 ${g.hints} 个候选`));
      if(g.parallel>1)box.append(node("p",`同时匹配上限 ${g.parallel} 对。按本机资源调整，按方案顺序组网。`,"muted"));
      if(g.options.methods?.length){
        const names=g.options.methods.map(k=>groundMethods[k]||k).join("、");
        const radius=g.options.methods.includes("gradient")?" · 方向梯度搜索半径 "+Math.min(g.options.search,g.options.gradient_search)+" px":"";
        box.append(node("p","匹配方法　"+names+radius));
      }
      if(g.craters){
        const cr=g.craters;
        box.append(node("p",`撞击坑检测表 ${cr.inputs.length} 景 · 计划核对 ${cr.pairs} 对 · ${cr.settings.methods.map(k=>k==="vote"?"位置投票":"三角图").join(" + ")} · ${({intensity:"局部亮度",directional:"方向梯度",agree:"双法一致"})[cr.settings.signal]}`));
        box.append(table(["序号","对应正射图","检测 / 初筛","检测来源","正射图 / 表摘要"],cr.inputs.map(f=>[
          f.index+1,f.name,f.total+" / "+f.eligible,f.job?"检测记录 "+f.job.slice(0,8):"手动导入",
          f.image_sha256.slice(0,10)+" / "+f.sha256.slice(0,10)])));
        for(const f of cr.inputs.filter(i=>i.transfer)){
          const v=f.transfer;
          const reasons={outside:"范围外",edge:"靠近边界",ambiguous:"多峰",low_correlation:"相关不足",
            no_support:"邻域缺测",flat:"纹理弱",inconsistent:"往返不一致"};
          const why=Object.entries(v.rejected).filter(([,n])=>n).map(([k,n])=>
            (k.startsWith("reverse_")?"反查":"")+(reasons[k.replace(/^reverse_/,"")]||k)+" "+n);
          box.append(node("p",`第 ${f.index+1} 景 · 原检测图 ${v.name}（${v.sha256.slice(0,10)}）· ${v.kept} 个双向核实 · 局部位移中位数 Δ列/行 ${v.median_px.join(" / ")} px · 最大往返 ${v.max_roundtrip_px} px`+
            (why.length?"。未采用　"+why.join("、"):"")));
        }
        const unknown=cr.inputs.reduce((n,r)=>n+r.saturation_unknown,0);
        if(unknown&&cr.settings.max_saturation!=null)box.append(node("p",unknown+" 个候选未提供饱和信息，未按风险比例排除。","muted"));
        if(cr.inputs.some(t=>!t.job))box.append(node("p","外部表由用户指定来源。原始图像版本须另行核实。","muted"));
      }
      if(g.changed)box.append(node("p","研究区已变化，本次匹配仍使用该正射版本的原始范围。","warning"));
      const choice=g.options.holdout||"check";
      if(g.options.stride)box.append(node("p",`正射格宽 ${g.options.block} px（${fmt(g.options.block*g.resolution_m," m")}） · 每 ${g.options.stride} 格留一格 · 偏移 ${g.options.seed} · ${{tune:"只作调参",check:"留作终检",both:"调参与终检分格保留"}[choice]}`));
      else box.append(node("p","未做空间留出，不可用拟合误差推断其他位置。","warning"));
      if(g.partition&&g.options.stride){
        const d=g.partition,short=(choice!=="check"&&!d.tune)||(choice!=="tune"&&!d.check);
        box.append(node("p",`整幅格网预分组 · 拟合 ${d.fit} 格 · 调参 ${d.tune} 格 · 终检 ${d.check} 格。`+
          (short?"有一组没有预留格，建议减小留出格宽或扩大范围。":"包括影像缺测范围，以实际量测结果为准。"),short?"warning":"muted"));
      }
      if(networkData)box.append(node("p",`初始拟合 ${g.fit} 条 · 调参留出 ${g.tune||0} 条 · 终检留出 ${g.check} 条${g.multi_view?` · 其中 ${g.multi_view} 条为多景同名点`:""} · 地形摘要 ${g.terrain.slice(0,12)}`));
      if(networkData&&g.spatial_counts&&g.options.stride){
        const cells=g.spatial_counts;
        box.append(node("p",`初始有效量测所在空间格 · 拟合 ${cells.fit} · 调参 ${cells.tune} · 终检 ${cells.check}`));
        if((choice!=="check"&&!cells.tune)||(choice!=="tune"&&!cells.check))box.append(node("p","预留格中存在没有合格样本的组。请检查有效区域和格宽，避免用同一批点同时调参和检验。","warning"));
      }
      if(g.support){
        const v=g.support;
        box.append(node("p",`正射采样 ${v.width} × ${v.height} · 间距约 ${(v.sx*g.resolution_m).toFixed(1)} × ${(v.sy*g.resolution_m).toFixed(1)} 米 · 计划中有共同纹理 ${fmt(v.textured)} 对 · 跨源 ${fmt(v.cross)} 对`));
        box.append(node("p","共同有值统计整幅正射采样。自动排序只参考拟合区纹理和窗口支撑，保留跨源候选。纹理邻近表示搜索窗内可能互相覆盖。未采到的窄条带可手动加入。通过实测后才能确认连接。","muted"));
      }else box.append(node("p","正射图按最多 128 × 128 格抽样排序。未采到共同有效像素时仍可手动试配。未成边和留出点不参与拟合。","muted"));
    }else if(s.mode==="import"){
      box.append(node("p",`已核对 ${fmt(s.rows)} 条量测 · ${fmt(s.count)} 条原始拟合连接 · CSV 摘要 ${s.sha256.slice(0,12)}`));
    }else{
    box.append(node("p",`计划尝试 ${s.count} / ${s.total} 对 · 足迹待核验 ${s.unlocated.length} 景 · 预期 ${s.possible.count} 个连接组 · 每对最多保留 ${s.max_matches} 条候选`));
    const priority=s.pairs.some(p=>p.reason==="manual")?"手动指定或选片带入的像对优先列入计划。":"";
    const texture=!networkData&&!current.region?"未划研究区，可直接按影像构网和联合平差。":
      "有研究区时，纹理仅统计区内共同采样格，外围连接仍可保留。";
    box.append(node("p",priority+"轮廓重叠以较小足迹为分母。"+texture+"实际连通性取决于量测。","muted"));
    }
    if(s.bypass){
      const {before:a,after:b,added,capacity}=s.bypass;
      box.append(node("p",`初次规划补绕行 ${added} 对（最多 ${capacity} 对） · 预计分组 ${a.count} → ${b.count} · 单路连接 ${a.weak_edges.length} → ${b.weak_edges.length} · 关键中转景 ${a.articulations.length} → ${b.articulations.length}`));
      box.append(node("p","以上仅按"+(s.guided?"拟合区共同或邻近纹理":"足迹重叠或共同纹理")+
        "估计，未把未知连接算入。请在构网后用连接图复核实测结果。","muted"));
    }
    if(s.possible.count>1)box.append(node("p","可能分组　"+s.possible.components.map(g=>g.map(i=>i+1).join("、")).join("　|　")+"。可补试跨组像对。","warning"));
    const tools=row(),toggle=node("select"),prev=btn("上一页",()=>draw(-1)),next=btn("下一页",()=>draw(1)),range=node("span"),tableBox=node("div");
    for(const [v,t] of [["","全部组合"],["planned","计划尝试"],["omitted","未安排"],...(s.guided?.support?[["cross","计划跨源"],["thin","计划无共同纹理"],...(s.pairs.some(p=>p.denser)?[["denser","加密补试"]]:[])]:[]),["failed","匹配失败"]])
      if(v!=="failed"||networkData)toggle.append(option(t,v));
    toggle.setAttribute("aria-label","筛选连接范围");tools.append(toggle,range,node("span",undefined,"spacer"),prev,next);
    if(s.bypass?.added)toggle.append(option("自动补绕行 · "+s.bypass.added+" 对","bypass"));
    box.append(tools,tableBox);let offset=0;
    toggle.onchange=()=>{offset=0;draw(0);};
    function draw(delta){
      const rows=s.pairs.filter(p=>{
        const v=toggle.value;
        if(v==="bypass")return p.bypass;
        return !v||(v==="denser"&&p.denser)||(v==="cross"&&p.planned&&p.cross)||(v==="thin"&&p.planned&&!p.common_texture)||(v==="planned"&&p.planned)||(v==="omitted"&&!p.planned)||(v==="failed"&&(p.failure||seen.get(p.left+"-"+p.right)?.failed));
      });
      offset=Math.max(0,Math.min(Math.max(0,Math.ceil(rows.length/50)-1),offset+delta));
      prev.disabled=!offset;next.disabled=(offset+1)*50>=rows.length;
      range.textContent=rows.length+" 对 · 第 "+(offset+1)+" 页";
      const listed=networkData?null:readLinks().keys;
      const body=rows.slice(offset*50,offset*50+50).map(p=>{
        const a=p.left,b=p.right,actual=seen.get(a+"-"+b),code=(a+1)+"-"+(b+1);
        const status=p.failure?"失败 · "+p.failure:actual?(actual.failed?"失败":actual.kept?"保留 "+actual.kept:"未保留"):p.planned?(networkData&&s.guided?"未成边":"待尝试"):"未尝试";
        const original=stereo.get(linkKey(a,b));
        const group=node("span",code+(p.bypass?" · 绕行":"")+(original?" · DEM "+original:""));
        if(!networkData&&!p.planned){
          const included=listed.has(linkKey(a,b));
          const add=btn(included?"已加入":"加入",()=>{
            const ids=[...chosen];
            if(ids[a]!==source[a].id||ids[b]!==source[b].id){
              add.disabled=true;group.append(node("span","影像已变更，请重新预览。","error"));return;
            }
            const {error,added}=appendLinks(readLinks(code));
            add.disabled=true;
            if(error)group.append(node("span",error,"error"));
            else{
              add.textContent="已加入";
              if(added)onAdded?.(added);
            }
          });
          add.disabled=included;group.append(" ",add);
        }
        const guidedRow=outcome=>{
          const label=source[a].name+" ＋ "+source[b].name;
          if(!s.guided.support)return [group,label,why[p.reason],fmt(p.common_texture),outcome];
          const counts=node("span",fmt(p.common_samples)+" / "+fmt(p.common_texture));
          counts.title="拟合区窗口共同有值 "+fmt(p.common_interior)+" 格，搜索窗内双向邻近纹理 "+fmt(p.nearby)+" 格";
          const reason=p.reason==="unknown"&&p.common_samples>0?"共同有值，拟合区支撑不足":why[p.reason];
          return [group,label,(p.cross?"跨源 · ":"")+(p.denser?"加密补试":reason),counts,outcome];
        };
        if(s.guided&&networkData&&p.rejected){
          const details=node("details");
          const names={landmark:"坑附近纹理",crater:"MatchCrater 提名",...groundMethods,gradient_dense:"方向梯度加密",dense_budget:"达到本对加密计算上限",gradient_reciprocal:"梯度反查不一致",gradient_empty:"梯度窗口无共区",gradient_weak:"梯度窗口纹理不足",unmeasured_crater:"坑附近纹理未通过",cluster:"邻近重复",geometry:"平移不一致",edge:"边缘或无效",reverse_edge:"反查无支持",ambiguous:"主峰不明确",inconsistent:"多尺度或反查不一致",weak_edge:"分布不足",holdout_buffer:"分区缓冲",empty_windows:"空窗",weak_windows:"弱纹理窗",tile_limit:"窗内限额",pair_limit:"像对限额",too_few:"数量不足",terrain:"缺地形",camera:"相机核验失败",duplicate:"重复位置",track_conflict:"同景位置冲突",holdout_conflict:"拟合与留出点冲突",reviewed:"已人工复核或锁定",reserved_pixel:"与受保护量测落在同一像元"};
          const held=actual?.check_tracks??p.check??p.held??0,tune=actual?.tune_tracks??p.tune??0;
          const risk=actual?.kept&&actual.kept<=s.guided.options.minimum;
          details.append(node("summary",status+" · 留出调参 "+tune+" / 终检 "+held+(risk?" · 支撑薄弱":"")+(actual?.kept&&!held?" · 缺终检":""),risk||actual?.kept&&!held?"warning":""));
          if(p.revisit)details.append(node("p",`仅加密拟合区 · 提名格宽 ${p.revisit.mesh_px} px · 采用间距 ≥ ${p.revisit.accepted_spacing_px} px · 另保留原留出提名 ${p.revisit.held} 条`));
          if(p.craters){
            const labels={fit:"拟合",tune:"调参",check:"终检"};
            details.append(node("p","检测表分区缓冲排除 "+p.craters.buffer+" 个"));
            for(const [purpose,v] of Object.entries(p.craters.groups)){
              const detail=Object.entries(v.windows).map(([key,n])=>{
                const i=key.indexOf("_"),method=key.substring(0,i),reason=key.substring(i+1);
                return (method==="vote"?"投票":method==="graph"?"三角图":"")+
                  (({insufficient:"数量不足",nominated:"有提名",no_model:"无模型",weak:"一致性不足"})[reason]||
                    ({ambiguous:"重复冲突",oversized:"密集窗分区抽稀",ties:"等价候选冲突"})[key]||key)+" "+n;
              });
              details.append(node("p",labels[purpose]+" · 左右候选 "+v.sizes.join(" / ")+" · 提名 "+v.nominated+" 对 · "+detail.join("，")));
            }
          }
          for(const [label,data] of [["提名",p.proposed],["采用",p.accepted_methods],["拦截",p.rejected]]){
            details.append(node("p",label+"　"+(Object.entries(data).map(([k,v])=>(names[k]||k)+" "+v).join("、")||"无")));
          }
          return guidedRow(details);
        }
        if(s.guided)return guidedRow(status);
        return [group,source[a].name+" ＋ "+source[b].name,why[p.reason],fmt(p.overlap,"%"),fmt(p.common_texture),status];
      });
      tableBox.replaceChildren(table(s.guided?["序号","影像","依据",s.guided.support?"共同有值 / 拟合纹理（格）":"共同有值格","状态"]:["序号","影像","依据","轮廓重叠","纹理格","状态"],body));
    }
    draw(0);return box;
  }
  async function previewPlan(valid,body){
    message(Object.values(body.guided?.detections?.catalogues||{}).some(r=>r.original)?
      "正在逐景复核旧底图与当前正射图。双向定位可能需要几分钟…":"正在核对月球坐标、足迹和已分析的纹理…");
    const data=await request("/plan",body);
    if(!valid())return;
    const ids=[...chosen];
    if(catalogPending||ids.length!==body.ids.length||ids.some((id,i)=>id!==body.ids[i])){
      planReview=null;
      message("影像已变化，请重新预览匹配范围。",true);
      return;
    }
    planReview={token:data.reviewed,empty:data.schedule.count===0};message();
    el("build-note").textContent=`计划尝试 ${data.schedule.count} / ${data.schedule.total} 对 · `+(data.schedule.guided?"按同版正射匹配":data.schedule.unlocated.length+" 景足迹未知");
    const report=el("report"),title=report.querySelector("h2"),feedback=node("div");
    title.textContent="匹配范围预览";
    let added=0;
    const changed=n=>{
      added+=n;
      title.textContent="匹配范围已修改";
      feedback.className="cn-row cn-plan-changed";
      const hint=node("span",`已加入 ${added} 对。下表仍为修改前的计划。`);
      hint.setAttribute("role","status");
      const refresh=btn("重新预览",()=>{
        if(!report.open||busy)return;
        report.close();
        // Large sets hide this button behind the guided first step. Always
        // invoke the preview handler here, never the submit handler.
        el("plan").click();
      });
      feedback.replaceChildren(hint,refresh);
    };
    el("report-body").replaceChildren(feedback,showPlan(data.schedule,null,changed));
    if(planReview.empty){
      const msg="没有可尝试的像对。请在预览表中加入确认有重叠的像对，或更换影像和连接方式。";
      feedback.append(node("p",msg,"warning"));
      el("build-note").textContent+="。"+msg;
    }
    if(data.lineage_warning){
      el("report-body").prepend(node("p",data.lineage_warning,"warning"));
      el("build-note").textContent+=" · "+data.lineage_warning;
    }
    report.showModal();report.scrollTop=0;
  }
  el("setup").oninput=event=>{
    planReview=null;
    if(el("message").dataset.field==="links")message();
    if(event.target===el("direct"))el("link-update").hidden=true;
    if(event.target===el("mode")&&el("mode").value==="manual")el("links").open=true;
    planning();buttons();
    if(!useTable())el("build-note").textContent=tooManyPairs()||chosen.size<2||!prefix?"":"设置已改变，构建前可重新预览。";
  };
  el("plan").onclick=()=>{if(el("setup").reportValidity())action(async valid=>{const body=await buildBody();if(valid())await previewPlan(valid,body);});};
  el("setup").onsubmit=event=>{
    event.preventDefault();if(useTable()||el("start").disabled||!leave())return;
    action(async valid=>{
      const body=await buildBody();if(!valid())return;
      const originals=Object.values(body.guided?.detections?.catalogues||{}).some(r=>r.original);
      if((chosen.size>12||originals)&&!planReview)return previewPlan(valid,body);
      if(originals)message("复核当前文件和冻结的位置。确认无变化后构网…");
      if(planReview)body.reviewed=planReview.token;
      const run=await request("",body);
      if(valid())startWatch(run);
    });
  };
  el("import-file").addEventListener("change",()=>{
    if(!busy&&el("message").dataset.field==="import")message();
    if(!busy){planReview=null;planning();buttons();}
  });
  el("import-clear").onclick=()=>{
    if(busy)return;
    el("import-file").value="";el("import-file").dispatchEvent(new Event("change",{bubbles:true}));
    showChosen();
    (el("start").disabled?el("find"):el("start")).focus();
  };
  function measureTemplate(images){
    const quote=value=>'"'+String(value).replaceAll('"','""')+'"';
    const rows=["point_id,file,image_id,sample_1based,line_1based,purpose"];
    for(const image of images){
      const name=/^[\s]*[=+@-]/.test(image.name)?"'"+image.name:image.name;
      rows.push(["P001",quote(name),quote(image.id),"","","fit"].join(","));
    }
    return "\uFEFF"+rows.join("\r\n")+"\r\n";
  }
  el("template").onclick=()=>{
    const images=[...chosen].map(id=>files.get(id));
    if(busy||images.length<2||images.length>64||images.some(v=>!v))return;
    const blob=new Blob([measureTemplate(images)],{type:"text/csv;charset=utf-8"});
    const link=node("a");
    link.href=URL.createObjectURL(blob);link.download="control-measures-template.csv";link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    message("模板已列出 "+images.length+" 景。请填入实测列、行，新增点时复制影像行并更换点号。");
  };
  el("import").onclick=()=>{
    const file=el("import-file").files[0],ids=[...chosen];
    if(guided()||el("import").disabled)return;
    if(!file||!file.size||file.size>6*1024**2)return message("请选择非空的 UTF-8 量测 CSV，最大 6 MiB。",true,"import");
    if(!leave())return;
    action(async valid=>{
      let csv;
      try{csv=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
      catch{throw Error("文件读取失败，请确认保存为 UTF-8 CSV。");}
      if(!valid())return;
      message("正在核对原像、点号和留出分组…");
      const run=await request("/import",{ids,csv,...recipeBody()});
      if(valid()){el("import-file").value="";showChosen();message();startWatch(run);}
    },"import");
  };
  el("retry").onclick=()=>{
    const {id,version,item,problem}=retrySelection();
    if(problem)return message(problem,true);
    if(!id||!leave())return;
    const body=version?{version,sha256:item.sha256}:{};
    action(async valid=>{const run=await request("/"+id+"/retry",body);if(valid())startWatch(run);});
  };
  function listRuns(records,select){
    historyReady=true;
    runs=records;
    layoutChoices();
    const history=el("history"),previous=history.value;
    history.replaceChildren();
    for(const run of records){
      const base=stamp(run.created_at)+" · "+run.inputs.length+" 景"+(run.imported?" · 导入":run.guided?" · 地形辅助":"")+
        (run.dem_pair_count?" · 原 DEM 组合 "+run.dem_pair_count+" 对":"");
      if(!run.versions.length)history.append(option(base+" · "+stages[run.status],run.id));
      run.versions.forEach((v,i)=>{
        const label=v.id.slice(0,8)+" · "+fmt(v.summary.points," 点")+" · 筛选 "+(run.versions.length-i);
        history.append(option(label+" · "+base,run.id+"/"+v.id));
      });
    }
    if(!history.length)history.append(option("暂无控制网记录",""));
    const key=select??(network?network.run_id+"/"+baseId:previous);
    if([...history.options].some(o=>o.value===key))history.value=key;
    else if(key!==undefined){
      // 运行完成后，同一条记录变成版本列表。不能回退到别的运行。
      const completed=records.find(r=>r.id===key)?.versions[0];
      if(completed)history.value=key+"/"+completed.id;
      else if(records.length){
        const empty=option("选择历史记录","");empty.disabled=true;history.prepend(empty);history.value="";
      }
    }
    const running=runs.find(active);
    el("activity").hidden=!running;
    clearTimeout(timer);
    if(running){
      el("stage").textContent=running.id.slice(0,8)+" · "+running.message+(running.reused?.images||running.reused?.pairs?` · 已复用 ${running.reused.images} 景、${running.reused.pairs} 对`:"")+(running.total?` · ${running.completed} / ${running.total}`:"");
      if(running.total){el("progress").max=running.total;el("progress").value=running.completed;}
      else el("progress").removeAttribute("value");
      timer=setTimeout(poll,1100);
    }
    buttons();
    if(watchId){
      const run=records.find(r=>r.id===watchId);
      if(run&&!active(run)){
        watchId=null;
        if(run.versions.length)loadNetwork(run.id,run.versions[0].id);
        else{tab(false);message(run.message||stages[run.status],run.status!=="cancelled");}
      }
    }
  }
  async function poll(){
    const owner=epoch,ticket=++historySeq;
    try{
      const records=await request("/runs");
      if(live(owner)&&historySeq===ticket)listRuns(records);
    }catch(error){
      if(live(owner)&&historySeq===ticket){message(error.message,true);timer=setTimeout(poll,3000);}
    }
  }
  el("watch").onclick=()=>{
    const running=runs.find(active);if(busy||!running)return;
    el("history").value=running.id;
    changeHistory();
    el("history").focus();
  };
  el("cancel").onclick=()=>action(async valid=>{
    const running=runs.find(active);if(!running||el("history").value!==running.id)return;
    const result=await request("/"+running.id+"/cancel",{});
    if(valid()){historySeq++;listRuns(runs.map(r=>r.id===result.id?result:r));}
  });
  function changeHistory(keepDraft=false){
    const [id,version]=el("history").value.split("/");
    const run=runs.find(r=>r.id===id);if(!run)return;
    if(!leave()){el("history").value=network.run_id+"/"+baseId;return;}
    watchId=null;buttons();
    if(version)return loadNetwork(id,version);
    else{
      dropNetwork();tab(false);
      const notes=[active(run)?"":run.message];
      if(!keepDraft){
        demRecipe=null;
        const same=!!ground&&run.guided===ground.run;
        if(run.guided&&!same)notes.push("地形辅助需从原正射重新带入。");
        else if(guided()&&!same)notes.push("已切回直接构网。");
        el("guided").checked=same;planReview=null;page=0;el("find").value="";
        chosen=available(run.inputs.map(f=>f.id));
        if(chosen.size!==run.inputs.length)notes.push("已跳过 "+(run.inputs.length-chosen.size)+" 景不可用影像。");
        groundFields();choices();showChosen();
      }
      message(notes.filter(Boolean).join(" "),["failed","interrupted"].includes(run.status));
      if(active(run))watchId=id;
    }
  }
  el("history").onchange=()=>changeHistory();
  async function loadNetwork(id,version){
    if(network&&(network.run_id!==id||baseId!==version)){
      dropNetwork();tab(false);buttons();
    }
    const owner=epoch,seq=++jobSeq;
    readingVersion=true;window.jointUI.showOffer(task,offerHint);
    el("history").value=id+"/"+version;message("正在读取控制网…");
    try{
      const data=await request("/"+id+"/review",{version});
      if(!live(owner)||jobSeq!==seq)return;
      message();setNetwork(data,version,true);
    }catch(error){if(live(owner)&&jobSeq===seq)message(error.message,true);}
    finally{if(live(owner)&&jobSeq===seq){readingVersion=false;window.jointUI.showOffer(task,offerHint);}}
  }
  function dropNetwork(){
    readingVersion=false;
    el("origin")?.remove();
    clearTimeout(searchDelay);pageTicket++;window.measurementUI.close();window.controlSupport.close();window.connectivityUI.close();window.jointUI.close();window.cameraReplay.close();jobSeq++;network=null;excluded.clear();baseId=null;focus=null;refs=[];byImage=[];pointMap.clear();filtered=[];
    disconnect();discardPictures();
    el("records").open=false;el("edit-search").value="";listEdits();csvDisplay=false;
    for(const k of ["summary","point","point-list","index","range","pair-select"])el(k).replaceChildren();
  }
  function setNetwork(data,version,reset=false,keep=false){
    if(network?.run_id!==data.run_id||network?.version!==data.version)el("origin")?.remove();
    clearTimeout(searchDelay);pageTicket++;
    if(reset||network?.run_id!==data.run_id){
      discardPictures();pairIndex=0;dual=false;el("records").open=false;
    }
    network=data;baseId=version;if(!keep)excluded.clear();focus=null;
    const w=data.window;
    el("page").hidden=!w;
    if(w){
      dual=w.pair!==null;pairIndex=w.pair??0;
      el("range").textContent=w.total?fmt(w.offset+1)+"–"+fmt(Math.min(w.total,w.offset+w.limit))+" / "+fmt(w.total):"暂无匹配";
      el("back").disabled=w.offset===0;el("forward").disabled=w.offset+w.limit>=w.total;
      el("page").title="按匹配分批显示，质量统计、重筛和导出使用完整网络";
    }else if(pairIndex>=data.pairs.length)pairIndex=0;
    pointMap=new Map(data.points.map(p=>[p.id,p]));
    // 一个候选匹配只保存一次，通过编号关联两景与像对。不同像对的同一条轨迹在全网列表中去重。
    refs=[];byImage=data.images.map(()=>[]);
    const listed=new Set();
    for(const pair of data.pairs){
      pair.first=refs.length;
      for(const match of pair.matches){
        const i=refs.length,track=match[6];
        const former=!track&&match[7]==="手动排除"?data.excluded_labels?.[match[8]??i+1]:null;
        refs.push({pair,match,former,listed:!track||!listed.has(track)});
        if(track)listed.add(track);
        byImage[pair.left].push(i);byImage[pair.right].push(i);
      }
    }
    const selector=el("pair-select");
    selector.replaceChildren(...data.pairs.map((p,i)=>option(
      `${p.left+1} ＋ ${p.right+1} · 保留 ${p.kept} / ${p.total} · ${data.images[p.left].name} ＋ ${data.images[p.right].name}`,i)));
    selector.value=pairIndex;
    if(!data.pairs.length){dual=false;pairIndex=0;}
    el("edit-search").value="";listEdits();
    el("id").value=w?.text??"";el("state").value=w?.state??(data.points.length?"kept":"");
    restoreFilters();summary();side(false);tab(true);showViews();buttons();
  }
  function listEdits(){
    const entries=Object.values(network?.overrides||{}),q=el("edit-search").value.trim().toLowerCase();
    const imported=network?.schedule?.mode==="import"||network?.schedule?.guided;
    const held=network?.summary?.reviewed;
    el("records").hidden=!entries.length;
    el("record-label").textContent=(imported?"原图量测":"人工记录")+" · "+fmt(entries.length)+" 点"+(held?.tune||held?.check?"（含留出）":"");
    el("edit-search").hidden=entries.length<=150&&!q;
    const types={horizontal:"平面",height:"高程",xyz:"三维"};
    const label=t=>t.track_id+" · "+window.measurementUI.stateName[t.status]+(types[t.kind]?" · "+types[t.kind]:"");
    const matches=q?entries.filter(t=>label(t).toLowerCase().includes(q)):entries;
    el("edits").replaceChildren(option(!matches.length?"无符合条件的记录":"选点看原图"+(matches.length>150?"（前 150 条）":q?" · "+matches.length+" 条":""),""),
      ...matches.slice(0,150).map(t=>option(label(t),t.track_id)));
    el("edits").hidden=!entries.length;
  }
  el("edit-search").oninput=listEdits;
  function editor(id,pair={left:0,right:1}){
    if(busy||!network)return;
    if(unsaved()||network.stale)return message("请先另存当前筛选，并检查来源影像是否有变化。",true);
    const origin=network,owner=epoch;
    const call=(kind,body)=>request("/"+origin.run_id+"/"+kind,{...body,base_version:origin.version});
    action(async valid=>{
      let track;
      try{track=await call("point",{track_id:id});}
      catch(e){
        if(!pair.review)throw e;
        if(valid()&&origin===network&&pair.review.live())pair.review.warn(e.message);
        return;
      }
      if(!valid()||origin!==network)return;
      if(pair.review&&!pair.review.live())return;
      window.measurementUI.open(origin,track,pair,call,(i,signal)=>artifact("image/"+i,signal),data=>{
        if(origin!==network||!live(owner))return;
        if(pair.review)window.jointUI.close();
        setNetwork(data,data.version);
        const index=refs.findIndex(r=>r.match[6]===data.edit_track);
        if(index>=0){
          if(dual)choosePair(network.pairs.indexOf(refs[index].pair),index);
          setFocus(index,true);
        }
        const record=data.overrides[data.edit_track];
        message("已另存 "+data.edit_track+" · "+window.measurementUI.stateName[record.status]+"。可查看变更影响，复核父版相机和运行。");
        poll();
      });
    });
  }
  el("new").onclick=()=>editor(null,network.pairs[pairIndex]);
  el("edits").onchange=()=>{
    const k=el("edits").value;el("edits").value="";
    if(k)editor(k,network.pairs[pairIndex]);
  };
  function refilter(save){
    if(!network)return;
    const source=network,base=baseId;
    const body={filters:save?network.filters:filters("thresholds"),save,base_version:base};
    if(excluded.size)body.excluded=[...excluded];
    action(async valid=>{
      const data=await request("/"+source.run_id+"/filter",body);
      if(!valid()||network!==source)return;
      setNetwork(data,save?data.version:base);
      if(save){
        message("已另存控制网，原版本保留在历史记录中。");
        await poll();
      }else message("已重筛自动候选，人工记录单独保留。可继续调整，或另存当前结果。");
    });
  }
  el("filter").onsubmit=e=>{e.preventDefault();refilter(false);};
  el("reset").onclick=()=>{
    if(busy||!network)return;
    if(excluded.size){
      if(excluded.size>1&&!confirm("撤销本次全部 "+excluded.size+" 个剔除标记？已保存版本保持不变。"))return;
      excluded.clear();showPoint();buttons();
      message("已撤销全部剔除标记，本版量测保持不变。");
      el("points-tab").focus();
    }else if(network.version){
      restoreFilters();
      el("thresholds-ratio").focus();
    }else if(leave()){
      el("history").focus();
      loadNetwork(network.run_id,baseId);
    }
  };
  el("save").onclick=()=>refilter(true);
  el("build-tab").onclick=()=>tab(false);
  el("inspect-tab").onclick=()=>tab(true);
  el("points-tab").onclick=()=>side(false);
  el("filter-tab").onclick=()=>side(true);

  function sourceReview(data){
    const changed=data.stale_images||[],info=node("details",undefined,"cn-source-review");
    info.append(node("summary",changed.length+" 景原片已变化或无法读取 · 核对文件"));
    for(const i of changed){
      const image=data.images[i],name=node("div","第 "+(i+1)+" 景 · "+image.name);
      name.title=image.path||image.name;info.append(name);
    }
    info.append(node("p","请核对原文件的位置和版本。若使用替换影像，请重新构网并平差。"));
    return info;
  }
  function qualityWarnings(){
    const warnings=network.summary.warnings;
    // 已保存的旧版本仍含多景提示。只调整展示，不改动存档。
    if(network.images.length!==2)return warnings;
    return warnings.flatMap(w=>{
      if(w!=="1 条连接缺少绕行路径，建议补选桥接影像")return [w];
      return network.support?.without_checks||network.summary.reviewed?.check?[]:["未留出终检点，不能仅凭拟合偏差判断两景的相对精度"];
    });
  }
  function summary(){
    const s=network.summary,block=el("summary");block.replaceChildren();
    const held=s.reviewed?.tune||s.reviewed?.check;
    for(const [n,title] of [[network.images.length,"景"],[s.points,held?"拟合点":"同名点"],[s.measures,held?"拟合量测":"量测"],[s.kept,"保留匹配"]]){
      if(title==="保留匹配"&&network.images.length===2&&s.kept===s.points)continue;
      const span=node("span");span.append(node("strong",fmt(n)),title);block.append(span);
    }
    block.append(node("span",s.connected?"全网连通":s.components.length+" 个连通组","cn-tag"+(s.connected?"":" cn-alert")));
    const singles=s.components.filter(c=>c.length===1).map(c=>c[0]+1);
    if(singles.length)block.append(node("span","孤立影像 "+singles.join("、"),"cn-tag cn-alert"));
    if(held)block.append(node("span",`另留出　调参 ${s.reviewed.tune||0} · 终检 ${s.reviewed.check||0}`,"cn-tag"));
    if(network.window)block.append(node("span","仅绘制本批匹配","cn-tag"));
    if(!network.version)block.append(node("span","预览","cn-tag cn-alert"));
    if(s.excluded)block.append(node("span","累计手动剔除 "+s.excluded,"muted"));
    block.append(node("span",undefined,"spacer"));
    if(network.version&&network.base_version){
      const impact=btn("变更影响",showImpact);impact.id="cn-impact";
      impact.title="与父版比较并定位相关相机解和生产运行";
      block.append(impact);
    }
    const count=qualityWarnings().length;
    block.append(btn("质量详情"+(count?" · "+count+" 条提示":""),quality));
    if(network.stale_images?.length)block.append(sourceReview(network));
  }
  function table(headers,rows){
    const t=node("table"),head=t.createTHead().insertRow(),body=t.createTBody();
    for(const title of headers)head.append(node("th",title));
    for(const cells of rows){
      const row=body.insertRow();
      for(const cell of cells)row.insertCell().append(cell);
    }
    return t;
  }
  function showImpact(){
    if(!network?.version||!network.base_version||unsaved()||busy)return;
    const source=network,owner=epoch,dialog=el("report"),body=el("report-body");
    const here=()=>live(owner)&&network===source&&!unsaved();
    action(async valid=>{
      const report=await request("/"+source.run_id+"/support",{view:"impact",base_version:source.version});
      if(!valid()||!here()||report.version!==source.version||report.parent!==source.base_version)return;
      const ids=list=>list.map(i=>i+1).join("、")||"无";
      async function parent(preferred){
        if(!here())return;
        dialog.close();
        await loadNetwork(source.run_id,report.parent);
        if(live(owner)&&network?.run_id===source.run_id&&network.version===report.parent&&preferred)showAdjustment(preferred);
      }
      const view=id=>btn(id,async()=>{
        if(!here())return;
        dialog.close();
        try{await window.productionUI.showRun(id);}
        catch(e){if(live(owner))message(e.message,true);else status(e.message,true);}
      });
      dialog.querySelector("h2").textContent="量测版本变更影响";
      body.replaceChildren(btn("查看父版 "+report.parent.slice(0,8),()=>parent()),
        node("p",`当前版本 ${report.version.slice(0,8)} · 拟合地物变化 ${report.fit_tracks} 个 · 留出记录变化 ${report.held_tracks} 个 · 双景直接量测变化 ${report.pairs.length} 对`),
        node("p","拟合量测直接变化的影像序号　"+ids(report.direct)));
      if(report.held_tracks)body.append(node("p","调参或终检记录有变化，请按同一留出集合重新核对结果。","warning"));
      if(report.direct.length){
        body.append(node("p","以下为父版的关联记录。列出涉及变化的整组相机，含锚景。用新量测生产时请重新求解并核对下游，旧版可回看。","muted"));
        if(report.solutions.length)body.append(table(["相机解编号 · 点击回看","需复核的解算组（景号）"],
          report.solutions.map(r=>[btn(r.id,()=>parent({id:r.id,sha256:r.sha256})),r.groups.map(ids).join(" / ")])));
        else body.append(node("p","未查到可核验的关联相机解。"));
        const kinds={pair:"双景量测",camera:"改正相机",derived:"上游引用"};
        const states={queued:"排队中",running:"运行中",succeeded:"已完成",failed:"失败",interrupted:"已中断",cancelled:"已停止"};
        if(report.runs.length)body.append(table(["生产运行编号 · 点击回看","方案","状态","引用依据"],
          report.runs.map(r=>[view(r.id),r.title,states[r.status]||r.status,
            kinds[r.kind]+" · "+(r.via?r.via.slice(0,8):"景号 "+ids(r.indices))])));
        else body.append(node("p","未查到可核验的关联生产运行。"));
        body.append(node("p","仅按本任务内的版本和冻结快照追溯。上游引用表示可能受影响，实际变化仍需复核。","muted"));
      }else body.append(node("p","未发现拟合输入变化。仅编辑锁或留出记录变化时，不推断相机需要更新。"));
      for(const issue of report.issues)body.append(node("p",issue,"warning"));
      dialog.showModal();
    });
  }
  const rejection=p=>Object.entries(p.rejected||{}).map(([reason,n])=>reason+" "+n).join(" · ");
  function supplementControls(){
    const source=network,report=el("report"),owner=epoch;
    const pane=node("section",undefined,"cn-supplement"),head=row(),panel=node("div");
    const open=btn("补试连接",load);
    open.id="cn-supplement-open";
    let route=null,focusRoute;
    open.inspectRoute=target=>{
      route=target;
      if(focusRoute){panel.hidden=false;open.textContent="收起补试";focusRoute();}
      else if(!open.disabled)load();
    };
    const info=node("span","可补试未安排的像对。启用方向梯度后，可对未成边的像对加密提名。","muted");
    head.append(open,info);pane.append(head,panel);
    const ready=()=>report.open&&live(owner)&&source===network&&pane.isConnected;
    const query=body=>request("/"+source.run_id+"/supplement",{version:source.version,...body});
    async function load(){
      if(panel.childElementCount){
        panel.hidden=!panel.hidden;
        open.textContent=panel.hidden?"查看补试连接":"收起补试";
        return;
      }
      if(unsaved()){info.textContent="请先另存量测或清除待剔除的标记，再从已保存版本补试。";return;}
      open.disabled=true;info.textContent="正在核对原版影像、相机和测量方法…";
      try{
        const data=await query({});
        if(!ready())return;
        if((!data.candidates.length||!data.capacity)&&!data.revisit?.length){
          info.textContent=data.capacity?"剩余像对没有可用的提名方式。可补充检测表或启用纹理匹配后重新构网。":"本次已达到可尝试的上限，请重新规划匹配范围。";
          return;
        }
        open.textContent="收起补试";render(data);
      }catch(e){if(ready())info.textContent=e.message;}
      finally{open.disabled=false;}
    }
    function render(data){
      const dense=data.revisit||[],entries=[...(data.capacity?data.candidates:[]),...dense];
      const recommended=entries.filter(v=>v.suggested);
      const selected=new Set(route?[]:recommended),fresh=()=>[...selected].filter(x=>!x.dense).length;
      const blocked=()=>!selected.size||fresh()>data.capacity;
      let offset=0,preview=null,ticket=0,sending=false;
      const tools=row(),filter=node("select"),box=node("div"),range=node("span"),bottom=row();
      info.textContent=`实测 ${data.current.count} 组 · ${data.current.weak_edges.length} 条连接没有绕行路径 · 可补试 ${entries.length} 对`;
      const keep=data.inherit;
      const notice=node("p",keep?
        `从已保存的 ${source.version.slice(0,8)} 分支。沿用 ${keep.tracks} 个地物、${keep.measures} 条量测，含 ${keep.inactive} 条停用量测和 ${keep.locked} 个带锁地物。新提名与人工记录、分组或锁定冲突时保留原量测，冲突另列复核。`:
        "补试沿用原自动版本的相机、参数、分组和检测表，另建控制网。只在实测通过后计入连通。","muted");
      for(const [key,label] of [["all","全部候选"],["selected","已勾选"],["joins","跨组"],["bypass","可绕行"],["cross","跨源"]])
        filter.append(option(label,key));
      if(dense.length){
        filter.append(option("拟合区加密 · "+dense.length+" 对","dense"));
        notice.append(node("span"," 加密只在拟合区增选方向梯度候选，沿用点间距、误差和原像核验标准。调参与终检区不加密。"));
      }
      filter.setAttribute("aria-label","筛选补试连接");
      const back=btn("上一页",()=>show(-1)),next=btn("下一页",()=>show(1)),hint=node("p");
      const count=node("strong"),check=btn("预览补试范围",()=>submit(false)),run=btn("另建控制网并补试",()=>submit(true));
      run.className="primary";check.id="cn-supplement-check";run.id="cn-supplement-start";
      hint.setAttribute("role","status");
      const batches=node("select");
      batches.id="cn-supplement-batches";batches.setAttribute("aria-label","补试推荐范围");
      let total=recommended.length;
      batches.append(option("基础推荐 · "+total+" 对","0"));
      for(const [i,batch] of (data.backups||[]).entries()){
        total+=batch.length;
        batches.append(option(`含 ${i+1} 组备选 · 共 ${total} 对`,String(i+1)));
      }
      batches.hidden=batches.options.length===1;
      if(!batches.hidden)notice.append(node("span"," 每组备选都按前面的推荐连接全部失败重新挑选。点击“使用推荐”替换当前勾选，所选连接一起补试。"));
      function reset(defaults){
        selected.clear();
        if(defaults){filter.value="all";entries.filter(v=>v.suggested||v.backup&&v.backup<=Number(batches.value)).forEach(v=>selected.add(v));}
        offset=0;change();show(0);
      }
      const pager=row();pager.append(range,back,next);
      const recommend=btn("使用推荐",()=>reset(true));
      recommend.hidden=!data.suggested.length;
      recommend.title="改用推荐的新增像对，清除手动勾选与加密选择";
      tools.append(filter,batches,recommend,btn("取消全选",()=>reset(false)),node("span",undefined,"spacer"),pager);
      if(dense.length){
        const suggested=dense.filter(x=>x.priority);
        if(suggested.length){
          const add=btn("勾选优先加密 "+suggested.length+" 对",()=>{
            suggested.forEach(x=>selected.add(x));filter.value="dense";offset=0;change();show(0);
          });
          add.id="cn-supplement-dense";
          tools.insertBefore(add,filter);
        }
      }
      bottom.append(count,node("span",undefined,"spacer"),check,run);
      const risk=node("p");
      risk.id="cn-supplement-route";risk.hidden=true;risk.setAttribute("role","status");
      const scope=option("当前风险","route");
      function describeRoute(){
        if(!route)return;
        const matches=entries.filter(route.matches);
        const p=route.preview(selected),outside=selected.size-p.selected;
        const forecast=p.isolated?"可为孤立景增加 "+p.selected+" 条连接":
          "若所选绕行对均成功，原组在失去该支撑后将从 "+p.before+" 组变为 "+p.after+" 组";
        risk.textContent=route.title+" · 候选 "+matches.length+" 对 · 已勾选 "+p.selected+" 对。"+
          (p.selected?forecast+"。":matches.length?"请勾选候选再预览。":"没有可直接补试的像对。可在原图另补地物或加入桥接影像。")+
          (outside?"另有 "+outside+" 对不属于此范围，也会一起补试。可先取消全选。":"")+
          (p.isolated?"":"仅计算原组内的直接绕行，实测后仍需确认使用了独立地物。");
        risk.className=outside||!matches.length?"warning":"muted";
      }
      focusRoute=()=>{
        risk.hidden=false;
        if(!scope.isConnected)filter.prepend(scope);
        scope.textContent=route.title;
        filter.value="route";offset=0;
        // Looking at a different risk invalidates the previous confirmation.
        change();show(0);
        filter.focus({preventScroll:true});risk.scrollIntoView({block:"center"});
      };
      panel.append(notice,risk,bottom,hint,tools,box);
      function change(){
        preview=null;ticket++;describeRoute();
        const added=fresh();
        count.textContent=`已勾选 ${selected.size} / ${entries.length} 对`+(dense.length?` · 新增 ${added} · 加密 ${selected.size-added}`:"")+
          (data.candidates.length>data.capacity?" · 最多新增 "+data.capacity+" 对":"");
        check.disabled=blocked();run.disabled=true;
        hint.textContent=added>data.capacity?"超过单网容量，请减少勾选。":selected.size?"请预览可能改善的连接和复用范围。":"请勾选连接。没有纹理依据的候选需要手动判断。";
        if(added>data.reuse_capacity&&added<=data.capacity){
          hint.textContent=`本次选择会降低每对点数上限，需要重新匹配全部像对。保留原上限最多可再选 ${data.reuse_capacity} 对。`;
        }
        hint.className=added>data.capacity||added>data.reuse_capacity?"warning":"muted";
      }
      function show(delta){
        const rows=entries.filter(x=>filter.value==="route"?route.matches(x):filter.value==="selected"?selected.has(x):filter.value==="bypass"?
          x.bridges||x.cuts:filter.value==="all"||x[filter.value]);
        offset=Math.max(0,Math.min(offset+delta,Math.ceil(rows.length/20)-1));
        range.textContent=rows.length>20?`${rows.length} 对 · 第 ${offset+1} 页`:`${rows.length} 对`;
        back.hidden=next.hidden=rows.length<=20;
        back.disabled=!offset;next.disabled=(offset+1)*20>=rows.length;
        box.replaceChildren(table(["勾选","像对","候选作用","共同纹理格"],rows.slice(offset*20,offset*20+20).map(x=>{
          const a=x.left,b=x.right,c=node("input"),code=`${a+1} – ${b+1}`;
          c.type="checkbox";c.checked=selected.has(x);c.setAttribute("aria-label","补试 "+code);
          c.onchange=()=>{if(c.checked)selected.add(x);else selected.delete(x);change();if(filter.value==="selected")show(0);};
          const label=node("label",code+(x.dense?(x.priority?" · 优先加密":" · 加密"):"")+(x.cross?" · 跨源":"")+(x.suggested?" · 推荐":x.backup?" · 备选 "+x.backup:""));
          label.append(node("small",source.images[a].name+" ＋ "+source.images[b].name,"muted"));label.htmlFor=c.id="cn-more-"+a+"-"+b;
          const role=x.joins?"连接不同组":x.bridges||x.cuts?`可绕过 ${x.bridges} 条连接、${x.cuts} 个关键中转景`:"增加观测";
          return [c,label,role,x.texture?fmt(x.texture):x.nearby?"仅邻近":"待核验"];
        })));
      }
      async function submit(start){
        if(sending||start&&!preview||!ready()||unsaved())return;
        const pairs=items=>items.filter(x=>selected.has(x)).map(x=>[x.left,x.right]);
        const id=++ticket,body={links:pairs(data.candidates)};
        const retry=pairs(dense);
        if(retry.length)body.densify=retry;
        sending=true;check.disabled=run.disabled=true;
        if(start){body.reviewed=preview;panel.inert=true;}
        hint.textContent=start?"正在准备新的构网运行…":"正在复核连接和来源…";
        try{
          const d=await query(body);
          if(start){
            if(live(owner)&&network===source){report.close();startWatch(d);}return;
          }
          if(!ready()||id!==ticket)return;
          const {current:a,possible:b,previous,count,previous_max,maximum,reuse_possible,cached}=d.summary;
          preview=d.reviewed;
          hint.className=reuse_possible?"":"warning";
          hint.textContent=(retry.length?`拟合区加密 ${retry.length} 对，采用间距仍为 ${d.summary.spacing} px。`:"")+`共尝试 ${count} 对。若补试均成功，连通组 ${a.count} → ${b.count}，缺少绕行路径的连接 ${a.weak_edges.length} → ${b.weak_edges.length}，关键中转景 ${a.articulations.length} → ${b.articulations.length}。`+
            (d.summary.inherit?`复核原像及父版本摘要，保留已审核量测。仅匹配本次勾选的 ${selected.size} 对，每对最多 ${maximum} 个拟合点。原版仍可打开。`:
            reuse_possible?`原 ${previous} 对中 ${cached} 对有缓存，逐一核验并复用。缺失或损坏的匹配重算，全部量测重新反投。`:
              `总点数受限，每对上限从 ${previous_max} 降至 ${maximum}，需重新匹配全部像对。`);
        }catch(e){
          if(ready()&&ticket===id){preview=null;hint.className="warning";hint.textContent=e.message;}
        }finally{
          sending=false;panel.inert=false;
          check.disabled=blocked();run.disabled=!preview;
        }
      }
      filter.onchange=()=>{offset=0;show(0);};
      if(route)focusRoute();else{change();show(0);}
    }
    return pane;
  }
  function inheritedReview(supplement){
    const source=network,owner=epoch,keep=supplement.inherit;
    const panel=node("section",undefined,"cn-supplement"),tools=row(),content=node("div");
    const parent=btn(supplement.retry?"查看重试前版本":"查看补试前版本",()=>{
      if(!live(owner)||network!==source||!leave())return;
      el("report").close();
      loadNetwork(supplement.parent,supplement.version);
    });
    tools.append(parent);
    panel.append(node("p",`从 ${supplement.version.slice(0,8)} 继承 ${keep.tracks} 个地物、${keep.measures} 条量测，新增 ${supplement.additional_tracks} 个地物。旧版保留原有编辑与分组。`),tools,content);
    if(!supplement.conflicts||!source.version)return panel;
    const reason={reviewed:"已人工复核或锁定",holdout_conflict:"用途不一致",track_conflict:"地物或同景位置冲突",
      reserved_pixel:"与受保护量测落在同一像元"};
    const open=btn("复核隔离提名 · "+supplement.conflicts,()=>show(0));
    open.id="cn-inherited-conflicts";tools.append(open);
    let ticket=0;
    async function show(page){
      const id=++ticket;
      const valid=()=>id===ticket&&live(owner)&&network===source&&panel.isConnected;
      content.replaceChildren(node("p","正在核对补试版本…"));
      try{
        const result=await request("/"+source.run_id+"/supplement",{version:source.version,conflict_page:page});
        if(!valid())return;
        const pages=Math.ceil(result.total/25),nav=row();
        if(page)nav.append(btn("上一页",()=>show(page-1)));
        nav.append(node("span",`第 ${page+1} / ${pages} 页`));
        if(page+1<pages)nav.append(btn("下一页",()=>show(page+1)));
        const entries=result.items.map(item=>{
          const [left,right]=item.pair,links=row();
          for(const code of item.tracks){
            const action=btn(code,()=>{
              if(!valid()||unsaved())return;
              el("report").close();editor(code,{left,right,proposal:item});
            });
            action.disabled=!!source.stale||unsaved();
            links.append(action);
          }
          const coords=item.native.map(v=>v.map(k=>k.toFixed(2)).join(", ")).join(" ↔ ");
          return [`${left+1}–${right+1}`,reason[item.reason]||item.reason,
            ({fit:"拟合",tune:"调参",check:"终检"})[item.purpose],coords,links];
        });
        content.replaceChildren(node("p","此处保留补试时的冲突证据，未自动采用。点地物编号查原图并独立核实，修改需另存版本。请勿将留出点用于拟合。","warning"),nav,
          table(["景对","隔离原因","提名用途","提名列、行（0 基）","复核原量测"],entries));
      }catch(error){if(valid())content.replaceChildren(node("p",error.message,"warning"));}
    }
    return panel;
  }
  function sceneSupport(index,binding,peer=null,focusGap=null){
    if(!network?.version||unsaved())return;
    const source=network,owner=epoch;
    window.controlSupport.open({
      index,binding,peer,focusGap,network:source,
      inspect:body=>request("/"+source.run_id+"/support",{...body,base_version:source.version,...(binding?{binding}:{})}),
      overview:(i,signal)=>artifact("image/"+i,signal),
      edit:(id,pair)=>{
        if(!live(owner)||network!==source)return;
        window.connectivityUI.close();el("report").close();window.jointUI.close();
        editor(id,pair);
      }
    });
  }
  function connectivity(binding){
    if(!network?.version||unsaved())return;
    const source=network,owner=epoch;
    const more=!binding&&$("cn-supplement-open");
    window.connectivityUI.open({
      network:source,binding,
      inspect:()=>request("/"+source.run_id+"/support",{view:"network",base_version:source.version,...(binding?{binding}:{})}),
      original:(index,peer,adjusted,gap)=>sceneSupport(index,adjusted?binding:null,peer,gap),
      measure:(id,left,right)=>{
        if(!live(owner)||network!==source)return;
        el("report").close();window.jointUI.close();
        editor(id,{left,right});
      },
      supplement:more?route=>{
        if(!live(owner)||network!==source||!more.isConnected)return;
        if(route){more.inspectRoute(route);return;}
        more.scrollIntoView({block:"center"});
        if(more.textContent!=="收起补试")more.click();
        more.focus();
      }:null,
      pair:(left,right)=>{
        if(!live(owner)||network!==source)return;
        el("report").close();window.jointUI.close();
        el("state").value="kept";
        choosePair(source.pairs.findIndex(p=>p.left===left&&p.right===right));
      }
    });
  }
  function quality(){
    const s=network.summary,b=el("report-body"),opts=network.options;
    b.replaceChildren(node("p",network.schedule?.mode==="import"||network.schedule?.guided?network.algorithm:network.algorithm+" · "+model(opts.model)+" · 每景最多 "+opts.features+" 个特征 · 拟合容差 "+opts.tolerance+" px"));
    b.append(node("p","候选 "+fmt(s.candidates)+" 条 · 保留 "+fmt(s.kept)+" 条 · 连通组 "+s.components.map(group=>"["+group.map(i=>i+1).join("、")+"]").join("　")));
    if(network.version&&!unsaved()){
      const graph=btn("查看连接图",()=>connectivity(null));graph.id="cn-connectivity";
      b.prepend(graph);
    }
    if(network.support){
      const v=network.support;
      if(network.images.length===2){
        if(v.weak_edges.length)b.append(node("p","双景只有一条连接，没有绕行路径。无需为此增加第三景，请核对同名点及其分布。"));
        if(v.single_tracks.length)b.append(node("p","唯一支撑地物 "+v.single_tracks.join("、")));
      }else b.append(node("p","唯一支撑地物 "+(v.single_tracks.join("、")||"无")+" · 缺少绕行路径 "+
        (v.weak_edges.map(([a,z])=>(a+1)+"–"+(z+1)).join("、")||"无")+" · 多条匹配共用同一地物 "+v.repeated_tracks+" 个"));
      b.append(node("p","支持跨度为原图列、行方向的最外侧量测间距占比。边界外缺少直接量测，跨度内仍可能有空白。","muted"));
    }
    for(const warning of qualityWarnings())b.append(node("p",warning,"warning"));
    b.append(node("p","占格率表示 8 × 8 网格中含量测的格子比例。像对取两景较低值。拟合偏差以原图像素计，无法据此判定相机重投影精度。","muted"));
    if(unsaved())b.append(node("p","另存筛选版本后可检查每一景的量测分布和空白区。","muted"));
    b.append(table(["序号","影像","尺寸","特征","量测","占格率","列 / 行跨度","逐景复核"],network.images.map((f,i)=>
      [i+1,f.name,f.width+" × "+f.height,fmt(f.features),fmt(f.measures),fmt(f.coverage,"%"),f.span_pct?.map(v=>fmt(v,"%")).join(" / ")||"—",
       unsaved()?"待保存":btn("原图分布",()=>sceneSupport(i))])));
    b.append(node("p","点击像对编号检查两景之间的匹配。","muted"));
    b.append(table(["像对","保留 / 候选","中位偏差","P95","占格率","剔除原因与说明"],network.pairs.map((p,i)=>
      [btn((p.left+1)+" ＋ "+(p.right+1),()=>{el("report").close();choosePair(i);}),
        p.kept+" / "+p.total,fmt(p.median_px),fmt(p.p95_px),fmt(p.coverage,"%"),[p.note,rejection(p)].filter(Boolean).join(" · ")||"—"])));
    const state=runs.find(r=>r.id===network.run_id);
    if(network.schedule?.guided?.parallel>1&&state?.peak_pairs!=null){
      b.prepend(node("p","同时匹配上限 "+network.schedule.guided.parallel+" 对 · "+
        (state.peak_pairs?"实际最多同时调度 "+state.peak_pairs+" 对":"全部复用缓存")));
    }
    if(state?.reused?.images||state?.reused?.pairs)b.prepend(node("p",`续算复用 ${state.reused.images} 景特征、${state.reused.pairs} 对匹配`));
    if(network.schedule){
      const log=node("details");log.append(node("summary","查看全部组合和未尝试原因"));
      log.ontoggle=()=>{if(log.open&&log.children.length===1)log.append(showPlan(network.schedule,network));};
      b.prepend(log);
      const plan=network.schedule;
      if(plan.sift_retry){
        const t=plan.sift_retry;
        b.prepend(node("p",`继承 SIFT 版本 ${t.version.slice(0,8)} · 只重试 ${t.pairs.length} 对 · 隔离与原版占用像元相交的候选 ${t.isolated} 条`),
          btn("查看重试前版本",()=>{
            if(!leave())return;
            el("report").close();loadNetwork(t.parent,t.version);
          }));
      }
      const canDensify=plan.guided?.options?.methods?.includes("gradient")&&
        plan.pairs.some(p=>p.planned&&!p.denser&&!p.measured&&(p.nearby||p.common_interior));
      if(plan.guided?.support&&(plan.count<plan.total||canDensify)&&network.version&&!network.stale)
        b.prepend(supplementControls());
      if(plan.supplement){
        const a=plan.supplement;
        if(a.inherit)b.prepend(inheritedReview(a));
        const scope=a.retry?`重试 ${a.retry.length} 对 · 仍失败 ${plan.pairs.filter(p=>p.planned&&p.failure!=null).length} 对`:
          `增加 ${a.links.length} 对${a.densify?.length?" · 加密 "+a.densify.length+" 对":""}`;
        b.prepend(node("p",`来源 ${a.parent.slice(0,8)} · ${scope} · 实测连通组 ${a.current.count} → ${network.support.count} · 缺少绕行路径 ${a.current.weak_edges.length} → ${network.support.weak_edges.length} 条`));
      }
    }
    el("report").querySelector("h2").textContent="控制网质量";el("report").showModal();
  }
  el("report-close").onclick=()=>el("report").close();
  async function artifact(suffix,signal,body){
    const headers={Authorization:"Bearer "+sessionStorage.getItem("workbench-token")};
    const options={signal,headers};
    if(body!==undefined){
      headers["Content-Type"]="application/json";
      options.method="POST";options.body=JSON.stringify(body);
    }
    const response=await fetch("/api/"+root()+"/"+network.run_id+"/"+suffix,options);
    if(!response.ok)throw Error((await response.json()).error||"读取文件失败");
    return response.blob();
  }
  for(const format of ["json","csv"])el(format).onclick=()=>action(async valid=>{
    const blob=await artifact(network.version+"/export."+format);
    if(!valid())return;
    const a=node("a");a.href=URL.createObjectURL(blob);a.download="control-network."+format;a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  });
  el("replay").onclick=()=>{
    if(!network?.version||unsaved())return message("请先另存量测与筛选版本。",true);
    const run=network.run_id;
    window.cameraReplay.open(network,(suffix="",body)=>request("/"+run+"/readbacks"+suffix,body),
      (path,body)=>artifact("readbacks/"+path,undefined,body),table);
  };
  function showAdjustment(preferred=null){
    if(!network?.version||unsaved())return message("请先另存量测与筛选版本。",true);
    const source=network,run=source.run_id,owner=epoch;
    const review={
      load:(binding,index,filters)=>request("/"+run+"/support",{view:"residuals",base_version:source.version,binding,index,...filters}),
      open:(row,batch=[row],reviewUI)=>{
        // A failed solver has only diagnostic locations, no frozen residual table.
        if(!reviewUI){
          if(!live(owner)||network!==source||source.stale||unsaved())return;
          window.jointUI.close();
          return editor(row.track,{left:row.index,right:row.peer??(row.index===0?1:0)});
        }
        const navigate=position=>{
          if(!live(owner)||network!==source||source.stale||unsaved()||!batch[position]||!reviewUI.live())return;
          const {track,index,peer,rejected,length}=batch[position];
          editor(track,{left:index,right:peer??(index===0?1:0),
            review:{position,total:batch.length,navigate,peer,rejected,length,...reviewUI}});
        };
        navigate(0);
      }
    };
    window.jointUI.open(network,(suffix="",body)=>request("/"+run+"/solutions"+suffix,body),
      path=>artifact("solutions/"+path),table,sceneSupport,connectivity,preferred,review);
  }
  el("bundle").onclick=()=>showAdjustment();
  el("adjust").onclick=()=>action(async valid=>{
    const source=network,route=pairRoute(),index=pairIndex,mode=dual;
    const stillHere=()=>valid()&&source===network&&index===pairIndex&&mode===dual&&
      !!source?.version&&!source.stale&&!unsaved();
    if(!route||!stillHere())return;
    const used=await window.productionUI.useNetwork(route.ids,{run_id:source.run_id,version:source.version},stillHere);
    if(used===false){
      if(stillHere())message("已取消带入，保留当前控制网和原处理设置。");
    }else if(current?.id===source.task_id)status("已带入控制网 "+source.version.slice(0,8)+" 和两景影像，请检查双景平差方案。");
  });

  // 原图坐标从像素中心 0 开始；预览图和画布尺寸均不参与几何筛选。
  const measure=(ref,index)=>ref.match.slice(ref.pair.left===index?0:2,ref.pair.left===index?2:4);
  const candidateFor=i=>"候选 "+(refs[i].match[8]??(i+1));
  const labelFor=i=>refs[i].match[6]||refs[i].former||candidateFor(i);
  const qualityOf=ref=>ref.match[7]||"保留";
  function matchesFilter(ref,mode){
    return !mode||(mode==="kept")===!!ref.match[6];
  }
  function updateList(){
    const query=el("id").value.trim().toLowerCase(),mode=el("state").value,pair=network.pairs[pairIndex];
    const start=dual?pair.first:0,end=dual?start+pair.matches.length:refs.length;
    filtered=[];
    for(let i=start;i<end;i++){
      const ref=refs[i];
      if((dual||ref.listed)&&matchesFilter(ref,mode)&&
         (!query||labelFor(i).toLowerCase().includes(query)||ref.former&&candidateFor(i).includes(query)))filtered.push(i);
    }
    position=filtered.indexOf(focus);
    if(position<0&&focus!==null&&refs[focus].match[6])position=filtered.findIndex(i=>refs[i].match[6]===refs[focus].match[6]);
    if(position<0)position=filtered.length?0:-1;
    focus=filtered[position]??null;showPoint();paint();
  }
  function setFocus(index,center=false){
    focus=index;position=filtered.indexOf(index);
    if(position<0&&refs[index].match[6])position=filtered.findIndex(i=>refs[i].match[6]===refs[index].match[6]);
    if(position<0){el("id").value="";updateList();}
    side(false);showPoint();
    if(center)centerFocus(false);
    paint();
  }
  function focusedXY(image){
    if(focus===null)return null;
    const ref=refs[focus],point=pointMap.get(ref.match[6]);
    if(point)return point.measures.find(m=>m[0]===image)?.slice(1);
    return [ref.pair.left,ref.pair.right].includes(image)?measure(ref,image):null;
  }
  function centerFocus(zoom){
    el("overlay").checked=true;
    for(const view of viewers){
      const p=focusedXY(view.index);if(!p)continue;
      view.center=p;if(zoom)view.scale=Math.max(4,view.scale);
    }
    paint();
  }
  function showPoint(){
    el("prev").disabled=position<=0;el("next").disabled=position<0||position+1>=filtered.length;
    el("index").textContent=fmt(position+1)+" / "+fmt(filtered.length);
    const point=el("point"),list=el("point-list");point.replaceChildren();list.replaceChildren();
    if(focus===null){
      const pair=network.pairs[pairIndex];
      point.append(node("p",dual&&pair?.note?pair.note:network.summary.candidates?"没有符合显示条件的点。":"没有候选匹配。请在质量详情中检查像对说明。","muted"));
      const query=el("id").value.trim();
      if(query&&!el("records").hidden){
        point.append(btn("在原图记录中查找",()=>{
          el("records").open=true;el("edit-search").value=query;listEdits();
          el("edit-search").hidden=false;el("edit-search").focus();
        }));
      }
      return;
    }
    const ref=refs[focus],p=ref.pair,match=ref.match,id=match[6],marked=excluded.has(id);
    point.append(node("span",marked?"待剔除":id?"保留":"剔除","cn-tag"+(!id||marked?" cn-alert":"")),node("strong",labelFor(focus)));
    if(!id)point.append(node("p",qualityOf(ref)+(ref.former?" · "+candidateFor(focus):""),"error"));
    const metrics=["像对 "+(p.left+1)+" ＋ "+(p.right+1)];
    if(Number.isFinite(match[4]))metrics.push("近邻比 "+fmt(match[4],"",3));
    if(Number.isFinite(match[5]))metrics.push("偏差 "+fmt(match[5]," px"));
    point.append(node("p",metrics.join(" · ")));
    const track=pointMap.get(id)?.measures||[[p.left,...match.slice(0,2)],[p.right,...match.slice(2,4)]];
    const d=node("details");d.open=true;
    const title=node("summary"),mode=node("label",undefined,"cn-xy-mode"),toggle=node("input"),coords=node("div");
    toggle.type="checkbox";toggle.id="cn-xy-base";toggle.checked=csvDisplay;
    mode.append(toggle,"按 CSV 从 1 起算");mode.title="仅切换这里的显示。原图编辑和 JSON 从 0 起算。";
    d.append(title,mode,coords);
    function drawCoords(){
      const base=csvDisplay?1:0;
      title.textContent=track.length+" 景量测 · 列 / 行（从 "+base+" 起）";
      coords.replaceChildren(...track.map(([index,x,y])=>{
        const loc=node("p",(index+1)+"　"+fmt(x+base)+" / "+fmt(y+base),"muted");
        loc.title=network.images[index].name;return loc;
      }));
    }
    toggle.onchange=()=>{csvDisplay=toggle.checked;drawCoords();};drawCoords();
    point.append(d,btn("放大定位",()=>centerFocus(true)));
    if(!dual)point.append(btn("检查像对",()=>choosePair(network.pairs.indexOf(p),focus)));
    if(id&&network.version&&!network.stale)point.append(btn("原图量测",()=>editor(id,p)));
    if(id&&network.version&&!network.overrides?.[id]){
      const mark=btn(marked?"撤销标记":"标记剔除",()=>{
        if(busy)return;
        if(excluded.has(id))excluded.delete(id);else excluded.add(id);
        showPoint();buttons();paint();
        el("mark").focus({preventScroll:true});
      });
      mark.id="cn-mark";
      mark.title="标记后另存筛选结果，原版本保持不变";point.append(mark);
    }
    // 只绘制当前位置附近的一页，长列表也能逐点查看。
    const begin=Math.floor(position/40)*40;
    for(let k=begin;k<Math.min(filtered.length,begin+40);k++){
      const i=filtered[k],r=refs[i],b=btn("",()=>setFocus(i,true));
      b.setAttribute("aria-current",String(k===position));
      const info=excluded.has(r.match[6])?"待剔除":r.match[6]?(Number.isFinite(r.match[5])?fmt(r.match[5]," px"):"保留"):qualityOf(r);
      b.append(node("span",labelFor(i)),node("small",info));
      b.title=info;list.append(b);
    }
  }
  el("prev").onclick=()=>setFocus(filtered[position-1],true);
  el("next").onclick=()=>setFocus(filtered[position+1],true);
  async function pageMatches(update,track=null){
    clearTimeout(searchDelay);
    const before=network,ticket=++pageTicket,owner=epoch,w=before.window;
    const body={version:baseId,window:{pair:w.pair,offset:0,state:el("state").value,text:el("id").value,...update}};
    if(!before.version)body.filters=before.filters;
    const valid=()=>ticket===pageTicket&&live(owner)&&before===network;
    message("正在全网查找匹配…");
    try{
      const data=await request("/"+before.run_id+"/review",body);
      if(!valid())return;
      setNetwork(data,baseId,false,true);message();
      const i=track?refs.findIndex(r=>r.match[6]===track):-1;
      if(i>=0)setFocus(i,true);
    }catch(error){if(valid())message(error.message,true);}
  }
  el("back").onclick=()=>pageMatches({offset:network.window.offset-network.window.limit});
  el("forward").onclick=()=>pageMatches({offset:network.window.offset+network.window.limit});
  el("id").oninput=()=>{
    if(!network.window)return updateList();
    pageTicket++;clearTimeout(searchDelay);searchDelay=setTimeout(()=>pageMatches({}),220);
  };
  el("state").onchange=()=>network.window?pageMatches({}):updateList();

  function discardPictures(){
    imageRequest?.abort();imageRequest=null;pictures.clear();
  }
  function picture(index){
    if(pictures.has(index))return pictures.get(index);
    if(!imageRequest)imageRequest=new AbortController();
    const controller=imageRequest;
    const image=new Image();
    const info={image,ready:false};
    pictures.set(index,info);
    artifact("image/"+index,controller.signal).then(blob=>{
      if(controller.signal.aborted)return;
      const url=URL.createObjectURL(blob);
      image.onload=()=>{URL.revokeObjectURL(url);info.ready=true;paint();};
      image.onerror=()=>{URL.revokeObjectURL(url);info.error="预览图无法解码";paint();};
      image.src=url;
    }).catch(error=>{if(!controller.signal.aborted){info.error=error.message;paint();}});
    return info;
  }
  function paint(){
    if(frame)return;
    frame=requestAnimationFrame(()=>{
      frame=0;if(!network||el("review").hidden)return;
      for(const viewer of viewers)viewer.draw();
    });
  }
  const observer=new ResizeObserver(paint);
  function disconnect(){observer.disconnect();viewers=[];el("canvases").replaceChildren();}
  function changeZoom(view,factor,cursor=null){
    const scale=Math.max(1,Math.min(128,view.scale*factor));
    if(scale===1)view.reset();
    else if(cursor){
      const mult=(1-view.scale/scale)/view.unit;
      view.center=[view.center[0]+cursor[0]*mult,view.center[1]+cursor[1]*mult];
    }
    view.scale=scale;
  }
  const targets=view=>dual&&el("link").checked?viewers:[view];
  function moveZoom(view,factor,x,y){
    const w=view.canvas.clientWidth,h=view.canvas.clientHeight;
    for(const item of targets(view))changeZoom(item,factor,[x-w/2,y-h/2]);
    paint();
  }
  function addViewer(index,indices){
    const info=network.images[index],source=picture(index);
    const fig=node("figure",undefined,"cn-image"),head=row(),title=node("strong",(index+1)+" · "+info.name);
    title.title=info.path;head.append(title);
    if(!dual){
      head.append(btn("检查",()=>{
        const pairs=network.pairs.filter(p=>p.left===index||p.right===index);
        const best=pairs.sort((a,b)=>b.kept-a.kept||b.total-a.total)[0];
        if(best)choosePair(network.pairs.indexOf(best));else message("此景未安排像对。可在构建时添加手动连接。",true);
      }));
    }
    const canvas=node("canvas"),caption=node("figcaption");
    canvas.setAttribute("aria-label","影像 "+(index+1)+" 的灰度预览与匹配点");
    const plot=node("div",undefined,"cn-plot");plot.append(canvas);
    fig.append(head,plot,caption);el("canvases").append(fig);
    const view={index,canvas,unit:1,indices,reset(){
      this.scale=1;this.center=[(info.width-1)/2,(info.height-1)/2];
    },draw(){
      const w=canvas.clientWidth,h=canvas.clientHeight;if(!w||!h)return;
      const ratio=Math.min(devicePixelRatio||1,2);
      if(canvas.width!==Math.round(w*ratio))canvas.width=Math.round(w*ratio);
      if(canvas.height!==Math.round(h*ratio))canvas.height=Math.round(h*ratio);
      const ctx=canvas.getContext("2d");
      ctx.setTransform(ratio,0,0,ratio,0,0);ctx.clearRect(0,0,w,h);
      const u=this.unit=Math.min(w/info.width,h/info.height)*this.scale;
      this.center=this.center.map((v,i)=>Math.max(0,Math.min(v,(i?info.height:info.width)-1)));
      const ox=this.ox=w/2-this.center[0]*u,oy=this.oy=h/2-this.center[1]*u;
      if(!source.ready){
        ctx.textAlign="center";ctx.font="13px sans-serif";ctx.fillStyle="#d9e5f5";
        ctx.fillText(source.error||"正在读取灰度预览…",w/2,h/2,w-14);return;
      }
      ctx.imageSmoothingEnabled=u<4;
      ctx.drawImage(source.image,ox-u/2,oy-u/2,info.width*u,info.height*u);
      caption.textContent=fmt(info.measures)+" 量测 · 占格 "+fmt(info.coverage,"%")+" · "+fmt(this.scale,"×",1);
      if(!el("overlay").checked)return;
      const state=el("state").value;
      const marks=[[],[],[]];
      for(const i of indices){
        const {pair,match:m}=refs[i],id=m[6];
        if(state&&(state==="kept")!==!!id)continue;
        const offset=pair.left===index?0:2,x=ox+m[offset]*u,y=oy+m[offset+1]*u;
        if(x>=-5&&y>=-5&&x<w+5&&y<h+5)marks[id?excluded.has(id)?2:1:0].push(x,y);
      }
      // 同一屏幕小格只绘一个同类符号，缩放后自动展开，点检索始终遍历原坐标。
      for(const [kind,coords] of marks.entries()){
        const small=this.scale<2&&coords.length>(dual?1000:300);
        const r=small?1.4:dual?3:2.2,cells=new Set();
        ctx.beginPath();
        for(let i=0;i<coords.length;i+=2){
          const x=coords[i],y=coords[i+1],cell=Math.floor(y/4)*65536+Math.floor(x/4);
          if(cells.has(cell))continue;cells.add(cell);
          if(kind===1){ctx.moveTo(x+r,y);ctx.arc(x,y,r,0,Math.PI*2);}
          else{ctx.moveTo(x-r,y-r);ctx.lineTo(x+r,y+r);ctx.moveTo(x+r,y-r);ctx.lineTo(x-r,y+r);}
        }
        ctx.lineWidth=small?2:2.8;ctx.strokeStyle="#061b2d99";ctx.stroke();
        ctx.lineWidth=small?1.1:1.45;ctx.strokeStyle=["#ff8a73","#2be3e0","#ffa420"][kind];ctx.stroke();
      }
      const selected=focusedXY(index);
      if(selected){
        const x=ox+selected[0]*u,y=oy+selected[1]*u;
        ctx.beginPath();ctx.arc(x,y,8,0,Math.PI*2);
        ctx.moveTo(x-12,y);ctx.lineTo(x+12,y);ctx.moveTo(x,y-12);ctx.lineTo(x,y+12);
        ctx.lineWidth=4;ctx.strokeStyle="#152339";ctx.stroke();
        ctx.lineWidth=2;ctx.strokeStyle="#ffda41";ctx.stroke();
      }
    }};
    view.reset();viewers.push(view);observer.observe(canvas);
    let drag=null;
    canvas.onwheel=e=>{e.preventDefault();moveZoom(view,e.deltaY>0?.8:1.25,e.offsetX,e.offsetY);};
    canvas.onpointerdown=e=>{
      if(e.button!==0)return;
      canvas.setPointerCapture(e.pointerId);drag={x:e.clientX,y:e.clientY,moved:false};
    };
    canvas.onpointermove=e=>{
      if(!drag)return;
      const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
      if(!drag.moved&&Math.hypot(dx,dy)<3)return;
      for(const target of targets(view)){
        target.center[0]-=dx/target.unit;target.center[1]-=dy/target.unit;
      }
      drag={x:e.clientX,y:e.clientY,moved:true};paint();
    };
    canvas.onpointercancel=()=>{drag=null;};
    canvas.onpointerup=e=>{
      const click=drag&&!drag.moved;drag=null;
      if(!click||!el("overlay").checked)return;
      let best=13,found=null;
      const mode=el("state").value;
      for(const i of indices){
        const ref=refs[i];if(!matchesFilter(ref,mode))continue;
        const [x,y]=measure(ref,index),distance=Math.hypot(x*view.unit+view.ox-e.offsetX,y*view.unit+view.oy-e.offsetY);
        if(distance<best){best=distance;found=i;}
      }
      if(found!==null)setFocus(found,dual&&el("link").checked&&view.scale>1);
    };
  }
  el("minus").onclick=()=>{for(const v of viewers)changeZoom(v,.5);paint();};
  el("plus").onclick=()=>{for(const v of viewers)changeZoom(v,2);paint();};
  el("fit").onclick=()=>{for(const v of viewers)v.reset();paint();};
  el("overlay").onchange=paint;
  function showViews(){
    disconnect();val("grid",!dual);val("pair",dual);
    el("pair-tools").hidden=el("pair-info").hidden=!dual;
    el("canvases").dataset.images=dual?"2":network.images.length;
    el("canvases").classList.toggle("cn-dual",dual);
    if(dual){
      const p=network.pairs[pairIndex],indices=p.matches.map((m,j)=>p.first+j);
      addViewer(p.left,indices);addViewer(p.right,indices);
      el("pair-info").textContent=[model(p.model),"中位偏差 "+fmt(p.median_px," px"),"P95 "+fmt(p.p95_px," px"),
        "占格 "+fmt(p.coverage,"%"),p.note,rejection(p)].filter(Boolean).join(" · ");
    }else byImage.forEach((indices,i)=>addViewer(i,indices));
    updateList();buttons();
  }
  function choosePair(index,selected=null){
    if(network.window)return pageMatches({pair:index,text:""},refs[selected]?.match[6]);
    dual=true;pairIndex=index;el("pair-select").value=index;
    focus=selected;el("id").value="";showViews();
  }
  el("pair-select").onchange=()=>choosePair(Number(el("pair-select").value));
  el("pair").onclick=()=>choosePair(focus===null?pairIndex:network.pairs.indexOf(refs[focus].pair),focus);
  el("grid").onclick=()=>{if(network.window)return pageMatches({pair:null,text:""});dual=false;showViews();};

  async function nearbyMeasurements(source,owner,bar){
    const info=node("span","正在核对问题位置附近的原版拟合点…","muted");
    bar.append(info);
    const liveBar=()=>bar.isConnected&&live(owner)&&network?.run_id===source.run_id&&network.version===source.version;
    try{
      const data=await source.review.nearby();
      if(!liveBar())return;
      if(data.origin.run_id!==source.run_id||data.origin.version!==source.version||
         data.options.purpose!=="fit")throw Error("拟合点版本已变，未带入位置。");
      if(!data.markers.length){
        info.textContent=data.total?"当前版本没有可定位的拟合点，请手动查看原像。":"当前范围关联的影像没有保留的直接拟合连接。";
        return;
      }
      const guided=data.basis==="guided";
      info.textContent=(guided?"按构网时两端位置":"按改正相机两端位置")+" · 框内 "+data.inside+
        " 条 · 可定位 "+data.located+" / "+data.total+" 条拟合连接";
      const menu=node("select");
      menu.setAttribute("aria-label","问题位置附近的拟合同名点");
      for(const [i,m] of data.markers.entries()){
        const distance=m.inside?"两端在框内":"框外最远端距框 "+fmt(m.distance," m");
        menu.append(option(m.track+" · "+m.edge.map(k=>k+1).join(" ＋ ")+" · "+distance,i));
      }
      const currentMarker=()=>data.markers[Number(menu.value)];
      async function locate(){
        if(!liveBar())return;
        const m=currentMarker();
        const i=network.pairs.findIndex(p=>p.left===m.edge[0]&&p.right===m.edge[1]);
        if(i<0)return message("这条直接连接已不可用，请重新打开原版本。",true);
        if(network.window)await pageMatches({pair:i,text:m.track,state:"kept"},m.track);
        if(!liveBar()||currentMarker()!==m)return;
        const index=refs.findIndex(r=>r.pair===network.pairs[i]&&r.match[6]===m.track);
        if(index<0)return message("当前页未找到对应量测，请按点号核对原网。",true);
        if(!network.window){el("state").value="kept";choosePair(i,index);}
        setFocus(index);centerFocus(true);
      }
      const focusHere=btn("图上定位",()=>locate().catch(fail));
      const open=btn("查看两景原像",()=>{
        if(!liveBar())return;
        const m=currentMarker();
        const defect=(m.inside?"两端在框内":"较远端距框 "+fmt(m.distance," m"))+
          (guided?" · 构网时位置":" · 两端相对平面差 "+fmt(Math.hypot(...m.adjusted)," m"));
        window.jointObservations.open(data,{...m,guided,defect});
      });
      bar.append(menu,focusHere,open);
      if(data.inside)await locate();
    }catch(error){if(liveBar())info.textContent=error.message+" 可手动核对原网。";}
  }
  async function reviewOrigin(source,owner){
    const {ids,label,projection,back}=source.review;
    const indices=ids.map(id=>network.images.findIndex(f=>f.id===id));
    const match=indices.length===2&&indices.every(i=>i>=0)&&indices[0]!==indices[1]?
      network.pairs.findIndex(p=>indices.includes(p.left)&&indices.includes(p.right)):-1;
    if(match>=0)await choosePair(match);
    if(!live(owner)||network?.run_id!==source.run_id||network.version!==source.version)return;
    const bar=node("div",undefined,"cn-row"),text=node("span",label);
    bar.id="cn-origin";
    text.title=projection||"";
    if(ids.length&&match<0)text.append(node("span"," · 此网络没有这两景的直接匹配边","prod-gap"));
    if(source.adjustment)bar.append(btn("核对原相机解 "+source.adjustment.id.slice(0,8),()=>showAdjustment(source.adjustment)));
    bar.prepend(text);
    bar.append(btn("返回问题位置",()=>{
      if(unsaved())return message("请先另存控制网或还原未保存的调整，再返回成果。",true);
      back().catch(fail);
    }),btn("收起",()=>bar.remove()));
    el("message").after(bar);
    if(source.review.nearby&&!network.stale)await nearbyMeasurements(source,owner,bar);
  }
  async function open(){
    const changed=task!==current.id,requested=handOff?.ids,links=handOff?.links,version=handOff?.version;
    const back=handOff?.ground?.resume,runId=handOff?.runId;
    // Returning from local selection with the same images is a merge. The
    // draft positions are remapped by image id in updateOrder before merging.
    const incoming=handOff?.recipe||back?.demRecipe;
    const returning=!changed&&(links?.length||incoming)&&!ground&&!handOff.ground;
    const reuse=returning&&requested.length===chosen.size&&requested.every(id=>chosen.has(id));
    if(changed||handOff&&!reuse)demRecipe=null;
    if(incoming)demRecipe=incoming;
    const previous=!changed&&!handOff?el("history").value:null;
    const building=previous!==null&&!el("build").hidden;
    ground=handOff?.ground?{run:handOff.ground.run,version:handOff.ground.version,ids:back?.allIds||requested}:!handOff&&!changed?ground:null;
    handOff=null;close();task=current.id;
    const owner=epoch;
    if(changed){
      chosen.clear();el("setup").reset();el("find").value="";el("overlay").checked=el("link").checked=true;page=0;
      el("normal").open=el("links").open=el("strategy").open=el("import-box").open=false;
    }
    el("guided").checked=!!ground&&(!!requested||el("guided").checked);
    if(changed||requested){
      el("link-update").hidden=true;el("settings-scroll").scrollTop=0;
      if(!reuse){
        chosenOrder=[];el("direct").value="";el("links").open=false;
        if(requested&&!(returning&&el("mode").value==="all"))el("mode").value="auto";
      }
    }
    if(requested)el("find").value="";
    if(incoming)el("import-file").value="";
    resetLayout();el("layout").open=false;
    if(previous===null){el("ground-file").value="";el("ground-file").onchange?.();}
    planReview=null;
    setBusy(true);tab(false);message("正在读取任务影像和控制网记录…");
    el("choices").replaceChildren();el("chosen").replaceChildren();el("history").replaceChildren();el("guide").replaceChildren();
    try{
      const data=await request();if(!live(owner))return;
      prefix=data.prefix;maxEdges=data.max_edges;inputs=data.inputs;files=new Map(inputs.map(f=>[f.id,f]));
      const draft=requested||[...chosen];
      chosen=available(draft);
      message();page=0;choices();showChosen();
      const key=version?version.run_id+"/"+version.version:runId??(requested?"":previous??data.runs[0]?.id);
      listRuns(data.runs,key);
      if(key&&!el("history").value){
        message("指定的构网记录已不可用，请重新选择历史记录。",true);return;
      }
      if(version){
        await loadNetwork(version.run_id,version.version);
        if(live(owner)&&network?.run_id===version.run_id&&network.version===version.version){
          if(version.review)await reviewOrigin(version,owner);
          else if(version.adjustment)showAdjustment(version.adjustment);
        }
      }else if(requested){
        if(recipeIssue())message(recipeIssue(),true);
        else if(chosen.size!==requested.length)message("有影像无法用于构网，未带入推荐像对。请检查本地输入。",true);
        else if(incoming||links?.length){
          if(!reuse)el("strategy").open=false;
          const suggested=incoming?[...recipeLinks(),...links]:links;
          // Keep the editable list ready if the user later leaves "all".
          if(incoming&&el("mode").value==="all")appendLinks(readLinks(suggested.join(", ")));
          receiveLinks(suggested,true);
        }
        else message(`已带入 ${chosen.size} 景本地影像。请核对匹配设置后构建控制网。`);
      }else if(el("history").value){
        const same=previous===el("history").value;
        await changeHistory(same);
        if(!live(owner))return;
        if(same&&building&&network)tab(false);
      }
      if(!requested&&draft.length!==chosen.size&&previous!==null&&!network)
        message("有影像已不可用，请核对构网选择。",true);
    }catch(error){if(live(owner))message(error.message,true);}
    finally{if(live(owner))setBusy(false);}
    if(back&&live(owner)&&guided()){
      el("mode").value=back.mode;el("neighbors").value=back.neighbors;
      if(chosen.size===requested.length)el("direct").value=back.direct;
      el("links").open=back.mode==="manual";
      planning();buttons();
      if(back.matchFile){
        // A FileList is live in some WebKit builds. Rebuild it after reset.
        const picked=new DataTransfer();
        picked.items.add(back.matchFile);el("ground-file").files=picked.files;el("ground-file").onchange?.();
      }
      await craterForm.resume(back.saved);
    }
  }
  function close(){
    craterForm.reset();
    historyReady=false;
    catalogPending=catalogFocus=choiceAvailable=matchAvailable=false;
    epoch++;historySeq++;watchId=null;clearTimeout(timer);el("report").close();
    runs=[];prefix=maxEdges=null;inputs=[];files.clear();dropNetwork();el("activity").hidden=true;
  }
  function transfer(next){
    handOff=next;
    // 用户可取消离开尚未保存的版本，取消后不应在下一次刷新时再带入。
    try{
      window.workbenchView.show("control-panel");
      // open() consumes the handoff synchronously, before reading the catalog.
      return handOff!==next;
    }finally{handOff=null;}
  }
  function useInputs(ids,links=[],ground=null,recipe=null){
    return transfer({ids:[...ids],links:[...links],ground,recipe:recipe&&JSON.parse(JSON.stringify(recipe))});
  }
  function catalogAdded(id){
    if(id!==task||!live(epoch))return;
    catalogPending=busy;
    if(busy)return;
    action(async valid=>{
      const data=await request();
      if(!valid()||catalogPending)return;
      const first=!inputs.length;
      prefix=data.prefix;maxEdges=data.max_edges;
      inputs=data.inputs;files=new Map(inputs.map(f=>[f.id,f]));
      chosen=available([...chosen]);
      planReview=null;page=0;
      if(first){el("find").value="";el("settings-scroll").scrollTop=0;}
      choices();showChosen();
    });
  }
  function focusCatalog(id){
    if(id!==task||!live(epoch))return;
    catalogFocus=busy;
    if(!busy&&inputs.length&&!el("find").hidden&&!document.querySelector("dialog[open]"))el("find").focus();
  }
  function showVersion(version){transfer({version});}
  el("refresh").onclick=()=>{if(leave())open();};
  window.controlUI={open,close,catalogAdded,focusCatalog,useInputs,showVersion,sourceReview,unsaved,canLeave:()=>task!==current?.id||leave(),
    showRun(runId){transfer({runId});}};
})();
