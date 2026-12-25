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
  let planReview=null,chosenOrder="",pageTicket=0,searchDelay;
  let runs=[],inputs=[],files=new Map(),chosen=new Set(),page=0,busy=false;
  let network=null,baseId=null,pairIndex=0,dual=false,focus=null,excluded=new Set();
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
  function message(text="",error=false){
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
    if(inspect)paint();
  }
  function side(filter){
    el("filter").hidden=!filter;el("points").hidden=filter;
    val("filter-tab",filter);val("points-tab",!filter);
  }
  function buttons(){
    const running=runs.find(active);
    el("start").disabled=busy||!!running||!prefix||chosen.size<2||chosen.size>64;
    el("import").disabled=el("start").disabled;
    el("plan").disabled=busy||!prefix||chosen.size<2||chosen.size>64;
    el("preflight").disabled=busy||!!running||chosen.size<2||chosen.size>64;
    const source=runs.find(v=>v.id===el("history").value.split("/")[0]);
    el("retry").hidden=!source?.resumable||active(source);
    el("retry").textContent=source?.failed_pairs?.length?"重试失败像对":"断点续算";
    el("retry").disabled=busy||!!running;
    el("history").disabled=busy||!runs.length;
    for(const key of ["refresh","cancel","apply","json","csv","save","adjust","reset"])el(key).disabled=busy;
    if(!network)return;
    const saved=network.version&&!excluded.size;
    el("new").disabled=el("edits").disabled=busy||!saved||network.stale;
    el("json").disabled=el("csv").disabled=busy||!saved;
    el("save").disabled=busy||!!saved;
    el("apply").disabled=busy||!!excluded.size;
    el("apply").title=excluded.size?"先另存或取消手动剔除标记":"修改阈值后可再次筛选";
    el("replay").hidden=!network.schedule?.guided;
    el("replay").disabled=busy||!saved;
    el("replay").title=saved?"用已有联合解回读本版本调参组，不启动平差":"先另存量测版本";
    el("bundle").disabled=busy||!saved;
    el("bundle").title=saved?"用此版本的原像量测求解，或查看历史相机解":"先另存量测版本";
    el("pair").disabled=!network.pairs.length;
    el("filter-tab").hidden=network.schedule?.mode==="import"||!!network.schedule?.guided;
    const pair=network.pairs[pairIndex];
    const cub=pair&&[pair.left,pair.right].every(i=>/\.cub$/i.test(network.images[i].name));
    el("adjust").hidden=!(dual&&saved&&cub&&!network.stale&&pair.kept>=30);
    el("adjust").title="还需已定标并具备相机信息的两景 CUB";
    el("note").textContent=(network.stale?"来源影像已变化，仅供复查。":"")+
      (excluded.size?`已标记剔除 ${excluded.size} 个点，另存后重新计算连通性。`:
        !saved?"当前为筛选预览，另存后可导出。":dual&&cub?"平差需至少 30 条保留匹配和已定标相机影像。":"原图像素中心坐标在界面和 JSON 从 0 起算，CSV 从 1 起算。");
  }
  function setBusy(value){
    busy=value;buttons();
    for(const id of ["setup","filter"])for(const input of el(id).querySelectorAll("input,select"))input.disabled=value;
    groundFields();
  }
  async function action(work){
    if(busy)return;
    const ticket=epoch;
    setBusy(true);message();
    try{await work(()=>live(ticket));}
    catch(error){if(live(ticket))message(error.message,true);}
    finally{if(live(ticket))setBusy(false);}
  }

  function showChosen(){
    craterForm.sync(busy||!guided());
    const order=JSON.stringify([...chosen]);
    if(chosenOrder!==order){planReview=null;el("direct").value="";chosenOrder=order;}
    for(const i of el("choices").querySelectorAll("input"))i.checked=chosen.has(i.value);
    el("ready").textContent="已选 "+chosen.size+" / 64 景";
    el("chosen").replaceChildren();
    for(const id of chosen){
      const file=files.get(id),r=row(),title=node("span",(el("chosen").childElementCount+1)+" · "+file.name);title.title=file.path;
      const remove=btn("移除",()=>{chosen.delete(id);showChosen();});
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
    el("clear").disabled=!chosen.size;
    el("build-note").textContent=prefix?
      (chosen.size>=2?"共 "+(chosen.size*(chosen.size-1)/2)+" 种组合，可预览实际尝试范围。":"")+"构建影像间同名点。":"未检测到可用的匹配环境，请先检查运行环境。";
    buttons();
  }
  function choices(){
    const query=el("find").value.trim().toLowerCase(),limit=60;
    const pool=inputs.filter(f=>!guided()||ground.ids.includes(f.id));
    const items=pool.filter(f=>[f.name,f.path,f.product].join(" ").toLowerCase().includes(query));
    const apply=ids=>{chosen=new Set(ids);showChosen();message("已选 "+chosen.size+" 景，未改变本地输入勾选。");};
    el("all").disabled=!items.some(f=>f.eligible);
    el("all").onclick=()=>{
      if(busy)return;
      try{apply(window.imagePicker.combine(chosen,items.filter(f=>f.eligible).map(f=>f.id),"add",64));}
      catch(e){message(e.message,true);}
    };
    el("conditions").disabled=!pool.some(f=>f.eligible);
    el("conditions").onclick=()=>{
      if(busy)return;
      const source=inputs;
      window.imagePicker.inputs({title:"按条件选择控制网影像",items:pool.filter(f=>f.eligible),
        query:el("find").value,chosen,max:64,valid:()=>source===inputs&&!busy,change:apply});
    };
    const list=el("choices");list.replaceChildren();
    for(const file of items.slice(page*limit,(page+1)*limit)){
      const label=node("label"),box=node("input"),text=node("span");
      box.type="checkbox";box.value=file.id;box.disabled=!file.eligible;box.checked=chosen.has(file.id);
      box.onchange=()=>{
        if(box.checked&&chosen.size>=64){box.checked=false;message("最多添加 64 景影像，请先移除不需要的影像。",true);return;}
        if(box.checked)chosen.add(file.id);else chosen.delete(file.id);
        message();showChosen();
      };
      label.title=file.path;
      text.append(node("strong",file.name),node("small",file.reason||file.path));
      label.append(box,text);
      if(file.selected)label.append(node("em","任务已选"));
      list.append(label);
    }
    if(!items.length)list.append(node("p",inputs.length?"未找到匹配的影像。":"请先从「本地输入」登记影像，返回后即可选择。","muted"));
    el("count").textContent=fmt(items.length)+" 个文件 · 第 "+(page+1)+" / "+Math.max(1,Math.ceil(items.length/limit))+" 页";
    el("prev-page").disabled=!page;el("next-page").disabled=(page+1)*limit>=items.length;
    list.scrollTop=0;
  }
  el("find").oninput=()=>{page=0;choices();};
  el("prev-page").onclick=()=>{page--;choices();};
  el("next-page").onclick=()=>{page++;choices();};
  el("clear").onclick=()=>{chosen.clear();showChosen();message();};
  el("selected").onclick=()=>{
    const selected=inputs.filter(f=>guided()?ground.ids.includes(f.id):f.selected),valid=selected.filter(f=>f.eligible);
    if(!valid.length||valid.length>64){message(!valid.length?"请在本地输入中勾选可用影像。":"已勾选 "+valid.length+" 景可用影像，请手动选择其中 2–64 景。",true);return;}
    chosen=new Set(valid.map(f=>f.id));showChosen();
    message(selected.length>valid.length?"已跳过 "+(selected.length-valid.length)+" 个不可用文件。":"");
  };
  el("preflight").onclick=()=>action(async valid=>{
    const ids=[...chosen];
    await window.cameraReview.initial(ids,({links})=>{
      if(!valid()||JSON.stringify(ids)!==JSON.stringify([...chosen]))throw Error("控制网输入已变化，请重新复核。");
      const old=el("direct").value.trim().split(/[,，、;；\s]+/).filter(Boolean);
      const combined=new Set(old);
      for(const link of links)combined.add(link);
      el("direct").value=[...combined].join(", ");
      planReview=null;
      message(`已保存内嵌相机估算，带入 ${links.length} 对优先匹配。保留全部 ${chosen.size} 景和原有连接，桥接仍需实际匹配。`);
      el("direct").closest("details")?.setAttribute("open","");
    });
  });
  el("setup").addEventListener("invalid",e=>{if(e.target.closest("details"))e.target.closest("details").open=true;},true);
  let ground=null;
  const guided=()=>ground&&el("guided").checked;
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
        allIds:ctx.allIds,saved:ctx.saved,matchFile:el("ground-file").files[0],direct:el("direct").value,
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
    el("selected").textContent=enabled?"载入本次全部相机":"使用已勾选";
    el("ground-fields").hidden=!enabled;
    el("layout-check").disabled=el("layout-apply").disabled=!enabled||busy;
    el("normal").hidden=el("import-box").hidden=enabled;
    el("ground-info").textContent=ground?`正射版本 ${ground.run.slice(0,8)}。仅选择同次运行的相机。各景独立量测，再用实际地形反投原图。留出格仅用于相对检验。`:"";
    for(const id of ["ground-fields","normal"]){
      for(const input of el(id).querySelectorAll("input,select"))input.disabled=busy||el(id).hidden;
    }
    const gradient=enabled&&el("gradient").checked;
    el("gradient-fields").hidden=!gradient;
    el("gradient-search").disabled=busy||!gradient;
    el("gradient").setAttribute("aria-expanded",String(gradient));
    el("start").textContent=enabled?"匹配并反投到原图":"构建控制网";
    craterForm.sync(busy||!enabled);
  }
  el("ground-parallel").onchange=()=>{
    planReview=null;
    el("parallel-note").hidden=el("ground-parallel").value==="1";
  };
  el("ground-remove").onclick=()=>{el("ground-file").value="";planReview=null;};
  el("guided").onchange=()=>{
    planReview=null;page=0;groundFields();
    if(guided()){
      const available=ground.ids.filter(id=>files.get(id)?.eligible);
      const original=chosen.size;
      chosen=new Set([...chosen].filter(id=>available.includes(id)));
      if(chosen.size<original)message("地形辅助模式只使用同一次正射的相机，已移出其他文件。");
    }
    choices();showChosen();
  };
  el("ground-more").addEventListener("invalid",()=>el("ground-more").open=true,true);
  async function buildBody(){
    const links=el("direct").value.trim().split(/[,，、;；\s]+/).filter(Boolean).map(v=>{
      const match=/^(\d+)[-–+](\d+)$/.exec(v);
      if(!match)throw Error("手动像对请按影像序号填写，例如 1-3, 2-4。");
      return [Number(match[1])-1,Number(match[2])-1];
    });
    const connections={mode:el("mode").value,links};
    if(el("neighbors").value)connections.neighbors=el("neighbors").valueAsNumber;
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
      return {ids,connections,guided:{run,hints,options:opts,detections,parallel:Number(el("ground-parallel").value)}};
    }
    return {ids:[...chosen],options:{features:el("features").valueAsNumber,model:el("model").value,
      tolerance:el("tolerance").valueAsNumber},filters:filters("initial"),connections};
  }
  function startWatch(run){
    dropNetwork();watchId=run.id;tab(false);listRuns([run,...runs.filter(r=>r.id!==run.id)],run.id);
  }
  function showPlan(schedule,networkData){
    const box=node("div"),s=schedule;
    const why={import:"导入量测",unknown:"足迹待核验",texture:"共同纹理",overlap:"足迹相交",disjoint:"无共区",not_requested:"手动范围外",manual:"手动指定",all:"全部组合"};
    const source=networkData?networkData.images:[...chosen].map(k=>files.get(k));
    const seen=new Map((networkData?.pairs||[]).map(p=>[p.left+"-"+p.right,p]));
    if(s.guided){
      const g=s.guided;
      why.texture=g.support?"拟合区有共同纹理":"正射共同有值";why.unknown="采样待核验";
      why.interior="窗口内有值";why.nearby="纹理邻近";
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
    box.append(node("p","轮廓重叠以较小足迹为分母。纹理仅统计研究区内的共同采样格，外围连接仍可保留。实际连通性取决于量测。","muted"));
    }
    if(s.possible.count>1)box.append(node("p","可能分组　"+s.possible.components.map(g=>g.map(i=>i+1).join("、")).join("　|　")+"。可补试跨组像对。","warning"));
    const tools=row(),toggle=node("select"),prev=btn("上一页",()=>draw(-1)),next=btn("下一页",()=>draw(1)),range=node("span"),tableBox=node("div");
    for(const [v,t] of [["","全部组合"],["planned","计划尝试"],["omitted","未安排"],...(s.guided?.support?[["cross","计划跨源"],["thin","计划无共同纹理"],...(s.pairs.some(p=>p.denser)?[["denser","加密补试"]]:[])]:[]),["failed","匹配失败"]])
      if(v!=="failed"||networkData)toggle.append(option(t,v));
    toggle.setAttribute("aria-label","筛选连接范围");tools.append(toggle,range,node("span",undefined,"spacer"),prev,next);
    box.append(tools,tableBox);let offset=0;
    toggle.onchange=()=>{offset=0;draw(0);};
    function draw(delta){
      const rows=s.pairs.filter(p=>{
        const v=toggle.value;
        return !v||(v==="denser"&&p.denser)||(v==="cross"&&p.planned&&p.cross)||(v==="thin"&&p.planned&&!p.common_texture)||(v==="planned"&&p.planned)||(v==="omitted"&&!p.planned)||(v==="failed"&&(p.failure||seen.get(p.left+"-"+p.right)?.failed));
      });
      offset=Math.max(0,Math.min(Math.max(0,Math.ceil(rows.length/50)-1),offset+delta));
      prev.disabled=!offset;next.disabled=(offset+1)*50>=rows.length;
      range.textContent=rows.length+" 对 · 第 "+(offset+1)+" 页";
      const body=rows.slice(offset*50,offset*50+50).map(p=>{
        const a=p.left,b=p.right,actual=seen.get(a+"-"+b),code=(a+1)+"-"+(b+1);
        const status=p.failure?"失败 · "+p.failure:actual?(actual.failed?"失败":actual.kept?"保留 "+actual.kept:"未保留"):p.planned?(networkData&&s.guided?"未成边":"待尝试"):"未尝试";
        const group=node("span",code);
        if(!networkData&&!p.planned){
          const add=btn("加入",()=>{
            el("direct").value=[el("direct").value,code].filter(Boolean).join(", ");
            planReview=null;add.disabled=true;add.textContent="已加入";
            el("build-note").textContent="已增加手动连接，请重新预览实际尝试范围。";
          });group.append(" ",add);
        }
        const guidedRow=outcome=>{
          const label=source[a].name+" ＋ "+source[b].name;
          if(!s.guided.support)return [group,label,why[p.reason],fmt(p.common_texture),outcome];
          const counts=node("span",fmt(p.common_samples)+" / "+fmt(p.common_texture));
          counts.title="拟合区窗口共同有值 "+fmt(p.common_interior)+" 格，搜索窗内双向邻近纹理 "+fmt(p.nearby)+" 格";
          return [group,label,(p.cross?"跨源 · ":"")+(p.denser?"加密补试":why[p.reason]),counts,outcome];
        };
        if(s.guided&&networkData&&p.rejected){
          const details=node("details");
          const names={landmark:"坑附近纹理",crater:"MatchCrater 提名",...groundMethods,gradient_dense:"方向梯度加密",dense_budget:"达到本对加密计算上限",gradient_reciprocal:"梯度反查不一致",gradient_empty:"梯度窗口无共区",gradient_weak:"梯度窗口纹理不足",unmeasured_crater:"坑附近纹理未通过",cluster:"邻近重复",geometry:"平移不一致",edge:"边缘或无效",reverse_edge:"反查无支持",ambiguous:"主峰不明确",inconsistent:"多尺度或反查不一致",weak_edge:"分布不足",holdout_buffer:"分区缓冲",empty_windows:"空窗",weak_windows:"弱纹理窗",tile_limit:"窗内限额",pair_limit:"像对限额",too_few:"数量不足",terrain:"缺地形",camera:"相机核验失败",duplicate:"重复位置",track_conflict:"同景位置冲突",holdout_conflict:"拟合与留出点冲突"};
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
    planReview=data.reviewed;message();
    el("build-note").textContent=`尝试 ${data.schedule.count} / ${data.schedule.total} 对 · `+(data.schedule.guided?"按同版正射匹配":data.schedule.unlocated.length+" 景足迹未知");
    el("report").querySelector("h2").textContent="匹配范围预览";
    el("report-body").replaceChildren(showPlan(data.schedule,null));
    if(data.lineage_warning){
      el("report-body").prepend(node("p",data.lineage_warning,"warning"));
      el("build-note").textContent+=" · "+data.lineage_warning;
    }
    el("report").showModal();
  }
  el("setup").oninput=()=>{planReview=null;el("build-note").textContent="设置已改变，构建前可重新预览。";};
  el("plan").onclick=()=>{if(el("setup").reportValidity())action(async valid=>{const body=await buildBody();if(valid())await previewPlan(valid,body);});};
  el("setup").onsubmit=event=>{
    event.preventDefault();if(!leave())return;
    action(async valid=>{
      const body=await buildBody();if(!valid())return;
      const originals=Object.values(body.guided?.detections?.catalogues||{}).some(r=>r.original);
      if((chosen.size>12||originals)&&!planReview)return previewPlan(valid,body);
      if(originals)message("复核当前文件和冻结的位置。确认无变化后构网…");
      if(planReview)body.reviewed=planReview;
      const run=await request("",body);
      if(valid())startWatch(run);
    });
  };
  el("import").onclick=()=>{
    const file=el("import-file").files[0],ids=[...chosen];
    if(!file||!file.size||file.size>6*1024**2)return message("请选择非空的 UTF-8 量测 CSV，最大 6 MiB。",true);
    if(!leave())return;
    action(async valid=>{
      let csv;
      try{csv=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());}
      catch{throw Error("文件读取失败，请确认保存为 UTF-8 CSV。");}
      if(!valid())return;
      message("正在核对原像、点号和留出分组…");
      const run=await request("/import",{ids,csv});
      if(valid()){el("import-file").value="";message();startWatch(run);}
    });
  };
  el("retry").onclick=()=>{
    const id=el("history").value.split("/")[0];
    if(!id||!leave())return;
    action(async valid=>{const run=await request("/"+id+"/retry",{});if(valid())startWatch(run);});
  };
  function listRuns(records,select){
    runs=records;
    layoutChoices();
    const history=el("history"),previous=history.value;
    history.replaceChildren();
    for(const run of records){
      const base=stamp(run.created_at)+" · "+run.inputs.length+" 景 · "+(run.imported?"导入 · ":run.guided?"地形辅助 · ":"");
      if(!run.versions.length)history.append(option(base+stages[run.status],run.id));
      run.versions.forEach((v,i)=>history.append(option(base+"筛选 "+(run.versions.length-i)+" · "+fmt(v.summary.points," 点"),run.id+"/"+v.id)));
    }
    if(!history.length)history.append(option("暂无控制网记录",""));
    const key=select||(network?network.run_id+"/"+baseId:previous);
    if([...history.options].some(o=>o.value===key))history.value=key;
    const running=runs.find(active);
    el("activity").hidden=!running;
    clearTimeout(timer);
    if(running){
      el("stage").textContent=running.message+(running.reused?.images||running.reused?.pairs?` · 已复用 ${running.reused.images} 景、${running.reused.pairs} 对`:"")+(running.total?` · ${running.completed} / ${running.total}`:"");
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
  el("cancel").onclick=()=>action(async valid=>{
    const running=runs.find(active);if(!running)return;
    const result=await request("/"+running.id+"/cancel",{});
    if(valid()){historySeq++;listRuns(runs.map(r=>r.id===result.id?result:r));}
  });
  function changeHistory(){
    const [id,version]=el("history").value.split("/");
    const run=runs.find(r=>r.id===id);if(!run)return;
    if(!leave()){el("history").value=network.run_id+"/"+baseId;return;}
    watchId=null;buttons();
    if(version)loadNetwork(id,version);
    else{
      dropNetwork();tab(false);message(active(run)?"":run.message,["failed","interrupted"].includes(run.status));
      chosen=new Set(run.inputs.filter(f=>files.get(f.id)?.eligible).map(f=>f.id));
      showChosen();
      if(active(run))watchId=id;
    }
  }
  el("history").onchange=changeHistory;
  async function loadNetwork(id,version){
    const owner=epoch,seq=++jobSeq;
    el("history").value=id+"/"+version;message("正在读取控制网…");
    try{
      const data=await request("/"+id+"/review",{version});
      if(!live(owner)||jobSeq!==seq)return;
      message();setNetwork(data,version,true);
    }catch(error){if(live(owner)&&jobSeq===seq)message(error.message,true);}
  }
  function dropNetwork(){
    clearTimeout(searchDelay);pageTicket++;window.measurementUI.close();window.controlSupport.close();window.connectivityUI.close();window.jointUI.close();window.cameraReplay.close();jobSeq++;network=null;excluded.clear();baseId=null;focus=null;refs=[];byImage=[];pointMap.clear();filtered=[];
    disconnect();discardPictures();
  }
  function setNetwork(data,version,reset=false,keep=false){
    clearTimeout(searchDelay);pageTicket++;
    if(reset||network?.run_id!==data.run_id){
      discardPictures();pairIndex=0;dual=false;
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
        refs.push({pair,match,listed:!track||!listed.has(track)});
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
    el("edit-search").hidden=entries.length<=150;
    const types={horizontal:"平面",height:"高程",xyz:"三维"};
    const label=t=>t.track_id+" · "+window.measurementUI.stateName[t.status]+(types[t.kind]?" · "+types[t.kind]:"");
    const matches=q?entries.filter(t=>label(t).toLowerCase().includes(q)):entries;
    el("edits").replaceChildren(option((network?.schedule?.mode==="import"||network?.schedule?.guided?"量测记录":"人工记录")+" · "+matches.length+(matches.length>150?"（前 150 条）":""),""),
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
      const track=await call("point",{track_id:id});
      if(!valid()||origin!==network)return;
      window.measurementUI.open(origin,track,pair,call,(i,signal)=>artifact("image/"+i,signal),data=>{
        if(origin!==network||!live(owner))return;
        setNetwork(data,data.version);
        const index=refs.findIndex(r=>r.match[6]===data.edit_track);
        if(index>=0){
          if(dual)choosePair(network.pairs.indexOf(refs[index].pair),index);
          setFocus(index,true);
        }
        const record=data.overrides[data.edit_track];
        message("已另存 "+data.edit_track+" · "+window.measurementUI.stateName[record.status]+"。可从人工记录重新查看。");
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
    if(network.version)restoreFilters();
    else if(leave())loadNetwork(network.run_id,baseId);
  };
  el("save").onclick=()=>refilter(true);
  el("build-tab").onclick=()=>tab(false);
  el("inspect-tab").onclick=()=>tab(true);
  el("points-tab").onclick=()=>side(false);
  el("filter-tab").onclick=()=>side(true);

  function summary(){
    const s=network.summary,block=el("summary");block.replaceChildren();
    for(const [n,title] of [[network.images.length,"景"],[s.points,"同名点"],[s.measures,"量测"],[s.kept,"保留匹配"]]){
      const span=node("span");span.append(node("strong",fmt(n)),title);block.append(span);
    }
    block.append(node("span",s.connected?"全网连通":s.components.length+" 个连通组","cn-tag"+(s.connected?"":" cn-alert")));
    const singles=s.components.filter(c=>c.length===1).map(c=>c[0]+1);
    if(singles.length)block.append(node("span","孤立影像 "+singles.join("、"),"cn-tag cn-alert"));
    if(s.reviewed?.tune||s.reviewed?.check)block.append(node("span",`调参 ${s.reviewed.tune||0} · 终检 ${s.reviewed.check||0}`,"cn-tag"));
    if(network.window)block.append(node("span","仅绘制本批匹配","cn-tag"));
    if(!network.version)block.append(node("span","预览","cn-tag cn-alert"));
    if(s.excluded)block.append(node("span","累计手动剔除 "+s.excluded,"muted"));
    block.append(node("span",undefined,"spacer"),btn("质量详情"+(s.warnings.length?" · "+s.warnings.length+" 条提示":""),quality));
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
      if(unsaved()){info.textContent="请先另存量测或清除待剔除的标记，再打开初始自动版本。";return;}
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
      const notice=node("p","补试沿用原自动版本的相机、参数、分组和检测表，另建控制网。人工编辑保留在原版本。只在实测通过后计入连通。","muted");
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
            (reuse_possible?`原 ${previous} 对中 ${cached} 对有缓存，逐一核验并复用。缺失或损坏的匹配重算，全部量测重新反投。`:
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
      b.append(node("p","唯一支撑地物 "+(v.single_tracks.join("、")||"无")+" · 缺少绕行路径 "+
        (v.weak_edges.map(([a,z])=>(a+1)+"–"+(z+1)).join("、")||"无")+" · 多条匹配共用同一地物 "+v.repeated_tracks+" 个"));
      b.append(node("p","支持跨度为原图列、行方向的最外侧量测间距占比。边界外缺少直接量测，跨度内仍可能有空白。","muted"));
    }
    for(const warning of s.warnings)b.append(node("p",warning,"warning"));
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
      const canDensify=plan.guided?.options?.methods?.includes("gradient")&&
        plan.pairs.some(p=>p.planned&&!p.denser&&!p.measured&&(p.nearby||p.common_interior));
      if(plan.guided?.support&&(plan.count<plan.total||canDensify)&&network.version&&!network.base_version&&!network.stale)
        b.prepend(supplementControls());
      if(plan.supplement){
        const a=plan.supplement;
        b.prepend(node("p",`补试来源 ${a.parent.slice(0,8)} · 增加 ${a.links.length} 对${a.densify?.length?" · 加密 "+a.densify.length+" 对":""} · 实测连通组 ${a.current.count} → ${network.support.count} · 缺少绕行路径 ${a.current.weak_edges.length} → ${network.support.weak_edges.length} 条`));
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
  el("bundle").onclick=()=>{
    if(!network?.version||unsaved())return message("请先另存量测与筛选版本。",true);
    const run=network.run_id;
    window.jointUI.open(network,(suffix="",body)=>request("/"+run+"/solutions"+suffix,body),
      path=>artifact("solutions/"+path),table,sceneSupport,connectivity);
  };
  el("adjust").onclick=()=>action(async()=>{
    const p=network.pairs[pairIndex];
    await window.productionUI.useNetwork([p.left,p.right].map(i=>network.images[i].id),{run_id:network.run_id,version:network.version});
    status("已带入控制网与两景影像，请核对相机信息和双景平差方案。");
  });

  // 原图坐标从像素中心 0 开始；预览图和画布尺寸均不参与几何筛选。
  const measure=(ref,index)=>ref.match.slice(ref.pair.left===index?0:2,ref.pair.left===index?2:4);
  const labelFor=i=>refs[i].match[6]||"候选 "+(refs[i].match[8]??(i+1));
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
      if((dual||ref.listed)&&matchesFilter(ref,mode)&&(!query||labelFor(i).toLowerCase().includes(query)))filtered.push(i);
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
      point.append(node("p",dual&&pair.note?pair.note:network.summary.candidates?"没有符合显示条件的点。":"没有候选匹配。请在质量详情中检查像对说明。","muted"));return;
    }
    const ref=refs[focus],p=ref.pair,match=ref.match,id=match[6],marked=excluded.has(id);
    point.append(node("span",marked?"待剔除":id?"保留":"剔除","cn-tag"+(!id||marked?" cn-alert":"")),node("strong",labelFor(focus)));
    if(!id)point.append(node("p",qualityOf(ref),"error"));
    point.append(node("p",`像对 ${p.left+1} ＋ ${p.right+1} · 近邻比 ${fmt(match[4],"",3)} · 偏差 ${fmt(match[5]," px")}`));
    const track=pointMap.get(id)?.measures||[[p.left,...match.slice(0,2)],[p.right,...match.slice(2,4)]];
    const d=node("details");d.open=true;
    d.append(node("summary",track.length+" 景量测 · 列 / 行（0 基）"));
    for(const [index,x,y] of track){
      const loc=node("p",(index+1)+"　"+fmt(x)+" / "+fmt(y),"muted");loc.title=network.images[index].name;d.append(loc);
    }
    point.append(d,btn("放大定位",()=>centerFocus(true)));
    if(!dual)point.append(btn("检查像对",()=>choosePair(network.pairs.indexOf(p),focus)));
    if(id&&network.version&&!network.stale)point.append(btn("原图量测",()=>editor(id,p)));
    if(id&&network.version&&!network.overrides?.[id]){
      const mark=btn(marked?"撤销标记":"标记剔除",()=>{
        if(busy)return;
        if(excluded.has(id))excluded.delete(id);else excluded.add(id);
        showPoint();buttons();paint();
      });
      mark.title="标记后另存筛选结果，原版本保持不变";point.append(mark);
    }
    // 只绘制当前位置附近的一页，长列表也能逐点查看。
    const begin=Math.floor(position/40)*40;
    for(let k=begin;k<Math.min(filtered.length,begin+40);k++){
      const i=filtered[k],r=refs[i],b=btn("",()=>setFocus(i,true));
      b.setAttribute("aria-current",String(k===position));
      const info=excluded.has(r.match[6])?"待剔除":r.match[6]?fmt(r.match[5]," px"):qualityOf(r);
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

  async function open(){
    const changed=task!==current.id,requested=handOff?.ids,links=handOff?.links,version=handOff?.version;
    const back=handOff?.ground?.resume;
    ground=handOff?.ground?{run:handOff.ground.run,version:handOff.ground.version,ids:back?.allIds||requested}:!handOff&&!changed?ground:null;
    handOff=null;close();task=current.id;
    window.jointUI.showOffer(task);
    const owner=epoch;
    if(changed){
      chosen.clear();el("setup").reset();el("find").value="";el("overlay").checked=el("link").checked=true;page=0;
    }
    el("guided").checked=!!ground&&(!!requested||el("guided").checked);
    if(requested)el("find").value="";
    resetLayout();el("layout").open=false;
    el("ground-file").value="";planReview=null;
    setBusy(true);tab(false);message("正在读取任务影像和控制网记录…");
    el("choices").replaceChildren();el("chosen").replaceChildren();el("history").replaceChildren();
    try{
      const data=await request();if(!live(owner))return;
      prefix=data.prefix;inputs=data.inputs;files=new Map(inputs.map(f=>[f.id,f]));
      chosen=new Set((requested||[...chosen]).filter(id=>files.get(id)?.eligible));
      message();page=0;choices();showChosen();
      listRuns(data.runs,data.runs[0]?.id);
      if(version){
        await loadNetwork(version.run_id,version.version);
      }else if(requested){
        el("mode").value="auto";planReview=null;
        el("direct").value=chosen.size===requested.length?(links||[]).join(", "):"";
        if(chosen.size!==requested.length)message("有影像无法用于构网，请检查本地输入。",true);
        else message(`已带入 ${chosen.size} 景本地影像。请核对匹配设置后构建控制网。`);
      }else if(data.runs.length)changeHistory();
    }catch(error){if(live(owner))message(error.message,true);}
    finally{if(live(owner))setBusy(false);}
    if(back&&live(owner)&&guided()){
      el("mode").value=back.mode;el("neighbors").value=back.neighbors;
      if(chosen.size===requested.length)el("direct").value=back.direct;
      if(back.matchFile){
        // A FileList is live in some WebKit builds. Rebuild it after reset.
        const picked=new DataTransfer();
        picked.items.add(back.matchFile);el("ground-file").files=picked.files;
      }
      await craterForm.resume(back.saved);
    }
  }
  function close(){
    craterForm.reset();
    epoch++;historySeq++;watchId=null;clearTimeout(timer);el("report").close();
    runs=[];prefix=null;inputs=[];files.clear();dropNetwork();el("activity").hidden=true;
  }
  function useInputs(ids,links=[],ground=null){handOff={ids,links,ground};window.workbenchView.show("control-panel");}
  function showVersion(version){handOff={version};window.workbenchView.show("control-panel");}
  el("refresh").onclick=()=>{if(leave())open();};
  window.controlUI={open,close,useInputs,showVersion,unsaved,canLeave:()=>task!==current?.id||leave()};
})();
