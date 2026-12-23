"use strict";
// Read-only remeasurement of reserved pairs in a camera replay.
(() => {
  const el=k=>$("cpr-"+k);
  const names={all:"全部",supported:"两种窗口检查通过",attention:"窗口需复核",nac:"NAC",shadowcam:"ShadowCam",cross:"跨传感器"};
  const changes={all:"全部变化",better:"双向减小",worse:"双向增大",mixed:"方向不一致",unchanged:"未变",missing:"无法比较"};
  const reasons={supported:"窗口检查通过",weak:"相关性偏弱",ambiguous:"相关峰不唯一",masked:"窗口含缺测",
    window_boundary:"窗口跨分区，请缩小半径",low_texture:"纹理不足",no_peak:"未找到相关峰",second_scale:"大窗口无峰",reciprocal:"往返不符",
    unstable:"两种窗口不一致",missing_source:"缺原始正射位置",outside:"超出格网",camera:"相机反投未通过",
    terrain:"缺地形支撑",unlocated:"端点未定位",near_fit:"临近拟合点",boundary:"临近分区边界",
    other_group:"跨分组",missing_nominal:"原相机未定位",common:"四项可比"};
  const fmt=v=>Number.isFinite(v)?v.toLocaleString("zh-CN",{maximumFractionDigits:3}):"—";
  const short=id=>id.slice(0,8);
  const keys=["radius_m","secondary_m","search_m"];
  const methods=["original","same","forward","reverse"];
  const columns=["原量测","原位置反投","左定右测","右定左测"];
  function opt(value,label){
    const o=node("option",label);o.value=value;return o;
  }
  function init(panel){
    panel.innerHTML=`
      <summary id="cpr-fine-caption">在更细的正射上重测调参点 · 可选</summary>
      <div class="cn-row">
        <label for="cpr-finer">逐景正射</label><select id="cpr-finer"></select>
      </div>
      <div id="cpr-radii" hidden>
        <label>小窗口半径（米）<input type="number" min="0" step="any" id="cpr-radius_m"></label>
        <label>大窗口半径（米）<input type="number" min="0" step="any" id="cpr-secondary_m"></label>
        <label>搜索半径（米）<input type="number" min="0" step="any" id="cpr-search_m"></label>
      </div>
      <p class="muted" id="cpr-fine-help"></p>
      <details id="cpr-fine-excluded" hidden>
        <summary></summary><ul></ul>
      </details>`;
  }
  function choose(s,data,reset){
    const select=el("finer"), list=data.finer||[];
    const prev=s.finer===undefined?"":select.value;
    s.finer=list;
    const problems=el("fine-excluded"),notes=data.fine_notes||[];
    problems.hidden=!notes.length;
    problems.open=!list.length&&notes.length>0;
    problems.querySelector("summary").textContent="查看不可选原因（"+notes.length+"）";
    problems.querySelector("ul").replaceChildren(...notes.map(t=>node("li",t)));
    select.replaceChildren(opt("","不重测，仅回读原量测"),...list.map(x=>opt(x.run,
      fmt(x.resolution_m)+" 米 · "+new Date(x.created_at).toLocaleString("zh-CN",{hour12:false})+" · "+short(x.run))));
    const selected=list.find(x=>x.run===prev);
    if(selected)select.value=prev;
    function display(defaults){
      const item=list.find(x=>x.run===select.value);
      el("radii").hidden=!item;
      el("fine-caption").textContent="在更细的正射上重测调参点 · "+
        (item?fmt(item.resolution_m)+" 米":list.length?"可选 "+list.length+" 版":"暂无可选正射");
      if(!item){
        el("fine-help").textContent=list.length?
          "可选择同任务下更细的原相机正射，对原调参点做双向重测。":
          "尚无可选正射。请在影像处理中使用同批原片、原相机、同一研究区和参考地形，生成格距小于 "+
          fmt(data.resolution_m)+" 米且与原网调参分区对齐的逐景正射。"+
          (data.block_m?"原分区边长 "+fmt(data.block_m)+" 米，需对应 256–2048 个整像元。":"")+
          "原版回读仍可用。";
        return;
      }
      const r=item.resolution_m;
      if(defaults){
        const unit=Math.min(data.resolution_m,8*r);
        keys.forEach((k,i)=>{el(k).value=Number(([14,20,8][i]*unit).toPrecision(8));});
      }
      el("fine-help").textContent="从 "+fmt(data.resolution_m)+" 米到 "+fmt(r)+" 米格网。窗口半径 "+
        fmt(6*r)+"–"+fmt(160*r)+" 米，大窗口须更大。搜索半径 "+fmt(5*r)+"–"+fmt(96*r)+
        " 米。只在原调参格内搜索，窗口跨分区时可缩小半径。双向重测均保留，不改原网与相机。";
    }
    select.onchange=()=>{display(true);reset();};
    for(const k of keys)el(k).oninput=reset;
    display(!selected);
  }
  function monitor(s,state){
    const cfg=state.remeasure,select=el("finer");
    if(!cfg){
      if(select.value){select.value="";select.onchange();}
      return "";
    }
    const available=s.finer?.some(x=>x.run===cfg.run);
    if(available&&cfg.request){
      if(select.value!==cfg.run||el("radii").hidden){
        select.value=cfg.run;select.onchange();
      }
      for(const k of keys)el(k).value=cfg.request[k];
    }else{
      // Older active jobs have no saved radii. Do not invent default settings.
      el("fine-caption").textContent="正在重测调参点 · "+fmt(cfg.resolution_m)+" 米 · "+short(cfg.run);
      select.value=available?cfg.run:"";
      el("radii").hidden=true;
      el("fine-help").textContent="已启动的记录缺少可回显参数或来源。完成后请刷新并查看复核记录。";
    }
    return " 正在用 "+fmt(cfg.resolution_m)+" 米正射重测调参点 · "+short(cfg.run)+"。";
  }
  function controls(s,busy){
    el("finer").disabled=busy||!s.finer?.length;
    for(const k of keys)el(k).disabled=busy||!el("finer").value;
  }
  function add(body){
    const run=el("finer").value;
    if(!run)return;
    const params={run};
    for(const k of keys){
      const v=el(k).valueAsNumber;
      if(!Number.isFinite(v)||v<=0)throw Error("请填写大于零的窗口半径与搜索半径，单位为米。");
      params[k]=v;
    }
    body.remeasure=params;
  }
  function preview(p){
    const f=p.remeasure;
    return f?" · 将在 "+fmt(f.resolution_m)+" 米正射核对 "+f.count+" 对原始位置 · 两种窗口半径 "+
      f.radius_px+" / "+f.second_px+" 像素 · 搜索半径 "+f.reach_px+" 像素":"";
  }
  function render(s,data,box,live,saveCsv){
    const result=data.result.remeasure;
    if(!result)return;
    const p=data.plan,cfg=p.remeasure,id=data.state.id,token=data.state.result_sha256;
    const panel=node("section"),{groups}=result,g=groups.all;
    panel.id="cpr-fine-result";
    const valid=()=>live(s)&&s.result===id&&panel.isConnected;
    const bar=node("div",undefined,"cn-row"),save=node("button","导出重测 CSV");
    const status=node("span",undefined,"muted");
    save.id="cpr-fine-export";
    save.onclick=async()=>{
      save.disabled=true;status.textContent="正在核对逐点表…";
      try{
        const blob=await s.download(id+"/"+token+"/remeasure.csv");
        if(valid())saveCsv(blob,"camera-remeasurement-"+short(id)+".csv");
        status.textContent="";
      }catch(e){status.textContent=e.message;}finally{save.disabled=false;}
    };
    const reuse=node("button","沿用本版参数");
    reuse.id="cpr-fine-reuse";
    reuse.disabled=!s.finer?.some(x=>x.run===cfg.request.run)||!s.sources.some(x=>x.source.id===p.source.id&&!x.reason);
    if(reuse.disabled)reuse.title="请核对本版所用的联合解和逐景正射是否仍可用";
    reuse.onclick=()=>{
      if(!valid()||s.busy||s.running)return;
      el("fine").open=true;
      el("source").value=p.source.id;el("source").dispatchEvent(new Event("change"));
      el("finer").value=cfg.request.run;el("finer").dispatchEvent(new Event("change"));
      for(const k of keys)el(k).value=cfg.request[k];
      el("scroll").scrollTop=0;el("radius_m").focus();
    };
    bar.append(node("h3",fmt(cfg.grid.resolution_m)+" 米正射重测 · "+g.paired+" / "+g.total+" 对可比"),
      node("span",undefined,"spacer"),status,reuse,save);
    const params=cfg.settings;
    const subset=Object.entries(groups).map(([k,v])=>[names[k],v.paired+" / "+v.total,
      ...methods.map(m=>fmt(v.errors[m].rmse)),v.comparisons.better||0,v.comparisons.worse||0]);
    panel.append(bar,node("p","同一联合解 · 正射 "+short(cfg.base_run)+" → "+short(cfg.request.run)+" · 窗口半径 "+
      params.radius_px+" / "+params.second_px+" 像素 · 搜索半径 "+params.reach_px+" 像素","muted"),
      node("p","下表为四项都有结果的同点相对平面 RMSE（米）。双向变化均与原量测比较。"),
      s.table(["分组","可比 / 全部",...columns,"双向减小","双向增大"],subset),
      node("p","原位置反投保留两端各自的原正射坐标。左定右测、右定左测分别固定一端，在另一景独立搜索。小窗口用于定位，大窗口用于核对稳定性。窗口检查与误差变化分开统计，未用于改正相机或检验绝对精度。","muted"));
    const details=node("details"),desc=node("summary","核对窗口质量、缺测原因及误差分布");
    const counts=m=>Object.entries(m).map(([k,n])=>(reasons[k]||k)+" "+n).join(" · ");
    details.append(desc,node("p","光学检查　"+counts(result.support)),node("p","回读结果　"+counts(result.status)),
      node("p","四项共同有效的 "+g.paired_tracks+" 个地物，按直接量测对统计，单位为米。"),
      s.table(["方法","中位数","P90","P95","最大值"],methods.map((key,i)=>[columns[i],
        ...["median","p90","p95","maximum"].map(m=>fmt(g.errors[key][m]))])));
    panel.append(details);box.append(panel);
    inspect(s,data,id,token,groups,valid,panel,saveCsv);
  }
  function inspect(s,data,id,token,groups,valid,panel,saveCsv){
    const p=data.plan,result=data.result,canLocate=result.remeasure.locations==="corrected_per_method";
    const list=node("details"),display=node("div"),toolbar=node("div",undefined,"cn-row cpr-actions");
    const group=node("select"),change=node("select"),search=node("input"),find=node("button","查找");
    const previous=node("button","上一页"),next=node("button","下一页"),note=node("span");
    list.id="cpr-fine-list";group.id="cpr-fine-group";change.id="cpr-fine-change";
    group.setAttribute("aria-label","重测分组");change.setAttribute("aria-label","重测变化");
    search.id="cpr-fine-search";search.placeholder="地物或影像 ID";search.maxLength=128;
    search.setAttribute("aria-label",search.placeholder);note.setAttribute("role","status");
    previous.id="cpr-fine-prev";next.id="cpr-fine-next";
    for(const k of Object.keys(groups))group.append(opt(k,names[k]));
    for(const [k,v] of Object.entries(changes))change.append(opt(k,v));
    toolbar.append(group,change,search,find,node("span",undefined,"spacer"),previous,next);
    const direction=node("select"),map=node("button","查看重测分布"),mapBar=node("div",undefined,"cn-row");
    direction.id="cpr-fine-direction";map.id="cpr-fine-map";map.disabled=true;
    direction.setAttribute("aria-label","重测对比方向");
    for(const key of ["forward","reverse","same"])direction.append(opt(key,columns[methods.indexOf(key)]));
    if(canLocate)mapBar.append(node("span","地图对照 · 原量测与"),direction,map);
    else if(groups.all.paired)mapBar.append(node("span","早期记录未保存各方向的回读位置。可沿用本版参数重新复核。","muted"));
    list.append(node("summary","查看重测明细及两景位置"),mapBar,toolbar,note,display);
    panel.append(list);
    let version=0,index=0,query="";
    const products=p.scene_map.map(x=>x.product);
    function observe(row,initial){
      if(!valid())return;
      window.jointObservations.open({origin:p,scenes:products,options:{purpose:"tune"},
        fine:{initial,call:args=>s.call("/"+id+"/remeasure-windows",{token,index:row.index,...args})}},row);
    }
    map.onclick=()=>{
      if(!valid()||s.busy||map.disabled)return;
      const variant=direction.value,name=direction.selectedOptions[0].textContent;
      const filter={token,variant,group:group.value,change:change.value,search:query};
      window.jointSupport.open({contrast:true,table:s.table,canNearby:true,
        nearbyExport:(options,location)=>s.download(id+"/remeasure-nearby.csv",{...filter,options,location}),
        saveNearby:blob=>saveCsv(blob,"remeasure-neighborhood-"+short(id)+"-"+variant+".csv"),
        title:"重测 · "+names[filter.group]+" · "+changes[filter.change],
        revision:result.revision,region:result.region,
        fineDirection:name,viewMeasurement:r=>observe(r.measurement,r.location==="A"?"original":variant),
        inspect:(options,location)=>s.call("/"+id+"/remeasure-map",{...filter,options,location}),
        options:{purpose:"tune",group:"all",scope:"common",solution_sha256:token},
        scenes:products.map((v,i)=>(i+1)+" · "+v)});
    };
    function cells(row){
      const btn=node("button",row.track,"link");
      btn.disabled=!row.available.length&&!Number.isFinite(row.errors.original);
      btn.title=btn.disabled?"缺少可回读的位置":"核对两景原图与正射，切换重测方向";
      btn.onclick=()=>observe(row,direction.value);
      const hint=reasons[row.status]||row.status,quality=reasons[row.support]||row.support;
      const product=node("div",row.edge.map(i=>products[i]).join(" / "),"muted");
      const label=node("div");label.append(btn,product);
      const support=node("span",row.status==="common"||hint===quality?quality:hint+" · "+quality);
      if(row.first)support.title="小窗口最低相关 "+fmt(row.first.score)+" · 与次峰差 "+fmt(row.first.gap)+
        " · 往返差 "+fmt(row.first.closure)+" 米";
      return [label,...methods.map(k=>fmt(row.errors[k])),changes[row.change],support];
    }
    async function load(page){
      const ticket=++version;
      previous.disabled=next.disabled=map.disabled=true;
      note.textContent="正在核对逐点记录…";display.replaceChildren();
      try{
        const response=await s.call("/"+id+"/remeasure",{token,group:group.value,change:change.value,page,search:query});
        if(!valid()||version!==ticket)return;
        index=response.page;
        previous.disabled=index===0;next.disabled=index+1>=response.pages;
        map.disabled=!response.paired||search.value.trim()!==query;
        map.textContent="查看重测分布（"+response.paired+" 对）";
        map.title=response.paired?"按所有页的可比量测定位。只有两端都在同一格时才计入该格。":"本组没有可比较的重测量测对";
        note.textContent=response.total?"共 "+response.total+" 对 · 第 "+(index+1)+" / "+response.pages+
          " 页 · 按双向最大变化量排列，点击地物查看位置。单位为米。":"没有符合条件的量测对。";
        if(response.total)display.append(s.table(["地物 / 左右影像",...columns,"变化","检查"],response.items.map(cells)));
      }catch(e){if(valid()&&version===ticket)note.textContent=e.message;}
    }
    list.ontoggle=()=>{if(list.open&&!version)load(0);};
    group.onchange=change.onchange=find.onclick=()=>{query=search.value.trim();load(0);};
    search.oninput=()=>{map.disabled=true;map.title="请先查找，再按筛选结果查看地图";};
    search.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();find.click();}};
    previous.onclick=()=>load(index-1);next.onclick=()=>load(index+1);
  }
  window.fineReview={init,choose,monitor,controls,add,preview,render};
})();
