"use strict";
(()=>{
  const el=id=>$("pr-"+id),dialog=$("pair-review"),form=el("form");
  const fmt=(n,u="")=>Number.isFinite(n)?Number(n.toFixed(2)).toLocaleString("zh-CN")+u:"待核验";
  const pct=n=>fmt(n,"%"),med=(row,k)=>row[k]?.median;
  const button=(title,action)=>{
    const b=node("button",title);b.type="button";b.onclick=action;return b;
  };
  const note=t=>node("p",t,"muted");
  const labels={eligible:"可组对",geometry:"测高条件弱",unknown:"待核验",excluded:"已排除",
    blocked:"局部遮挡",threshold:"低于面积门槛",texture:"成像条件不足",disjoint:"无共同有效样本",absent:"未进入相机组"};
  const methods={valid:"共同有效像元",signal:"共同对比度",texture:"共同纹理"};
  const textFields=["surface","strategy","mask"];
  const fields=["coverage","repeat","spacing","rmse","step","pixel_sigma","position_sigma",
    "min_angle","max_angle","ratio","min_common","sampling","height_m","visibility_m"];
  const names=row=>row.scenes.join(" ＋ ");
  const settings={spacing:"dem_m",coverage:"coverage",repeat:"repeat",rmse:"vertical_m"};
  let session=null,serial=0,frame=null;
  const live=s=>s&&session===s&&current?.id===s.task&&current.revision===s.revision&&dialog.open;
  const base=s=>"tasks/"+s.task+"/analysis/camera-review";
  const busy=s=>s.running||s.saving;
  function message(text,error=false){
    el("message").textContent=text;el("message").classList.toggle("error",error);
  }
  function info(text,error=false){
    el("feedback").textContent=text;el("feedback").classList.toggle("error",error);
  }
  function refresh(s){
    const count=s.result?.groups.length||0;
    const backups=Array.from(s.standby?.values()||[]);
    const tooMany=backups.length+count>128;
    const bad=backups.some(v=>!Number.isFinite(v.below)||v.below<0||v.below>100);
    el("apply").disabled=busy(s)||s.changed||!count||tooMany||bad;
    el("apply").textContent=s.saving?"正在核对…":tooMany?"主备合计超过 128 对":bad?"请修正备用门槛":
      backups.length?"带入主对 "+count+" · 备用 "+backups.length:count?"保存复核并带入 "+count+" 对":"保存复核并带入像对";
    s.updateStandby?.();
    if(s.initial){
      el("apply").disabled=busy(s)||s.changed||!s.result||count>768;
      el("apply").textContent=s.saving?"正在保存…":count?(s.solution.fromNetwork?"保存并加入优先匹配":"保存并带入控制网"):"保存检查记录";
    }
    for(const key of ["scene","swap","sample","overview","clear"])el(key).disabled=busy(s);
    el("density").disabled=busy(s)||!el("scene").value;
    el("run").textContent=s.imaging?"读取原图中…":s.running?"正在复核…":s.result?"重新复核":"开始复核";
    el("run").disabled=el("params").disabled=busy(s);
    el("history").disabled=busy(s)||s.loadingHistory;
    el("close").disabled=s.saving;
    el("stop").hidden=el("progress").hidden=!s.running;
    el("stop").disabled=s.stopping;
    el("stop").textContent=s.stopping?"停止中…":"停止";
    el("clear").hidden=!s.locked.size&&!s.excluded.size;
    el("clear").textContent=`清除 ${s.locked.size} 对锁定、${s.excluded.size} 对排除`;
    for(const select of el("data").querySelectorAll("[data-choice]"))select.disabled=busy(s);
  }
  function controls(s){
    const rmse=el("rmse").value!=="",fixed=el("surface").value==="height";
    if(rmse)el("mask").value="texture";
    el("mask").disabled=rmse;
    el("height_m").required=fixed;
    el("elevation").hidden=el("height_m").disabled=!fixed;
    el("visibility_m").disabled=el("distance").hidden=fixed;
    const missing=el("pixel_sigma").value===""||el("position_sigma").value==="";
    el("assumption").textContent=rmse&&missing?"高程目标已启用。请按依据填写两项标准差，缺项的区域标为待核验。":"填写每景、每轴标准差。可留空，仅核对成像和几何条件。";
    el("assumption").classList.toggle("pr-warn",rmse&&missing);
    refresh(s);
  }
  function changes(s){
    if(!live(s)||busy(s))return;
    if(s.result){
      s.changed=true;
      message("条件已更改，图表仍为上次结果。请重新复核。");
    }
    controls(s);
  }
  function read(s){
    const opts={locked:[...s.locked],excluded:[...s.excluded]};
    for(const k of textFields)opts[k]=el(k).value;
    for(const k of fields)opts[k]=el(k).value===""?null:Number(el(k).value);
    if(opts.surface==="height")opts.visibility_m=0;
    else opts.height_m=0;
    const data=s.initial?{initial:true,confirm_calibrated:el("confirm").checked}:{binding:s.solution.ref};
    return {...data,ids:s.solution.cameras.map(c=>c.image_id),revision:s.revision,
      target_version:s.target?.version,settings:opts};
  }
  function storePicture(s,image){
    const store=s.pictures,key=image.scene+"-"+image.step;
    if(!store.has(key)&&store.size>=16)store.delete(store.keys().next().value);
    store.set(key,image);
  }
  function setupPicture(s,pairImages=[]){
    el("images").hidden=!s.result;
    if(!s.result)return;
    const list=el("scene");
    list.replaceChildren(new Option("仅月球底图",""));
    s.sides=pairImages.map(v=>v.scene);
    for(const [i,pic] of pairImages.entries()){
      storePicture(s,pic);
      list.add(new Option((i?"右 · ":"左 · ")+pic.scene,pic.scene));
    }
    if(!pairImages.length){
      for(const item of s.result.images)list.add(new Option((item.sensor==="nac"?"NAC":"ShadowCam")+" · "+item.scene,item.scene));
    }
    el("swap").hidden=pairImages.length!==2;
    list.value=s.sides[0]||"";
    el("density").value="sample";
    for(const [key,step] of [["加密",2],["精细",1]]){
      const opt=el("density").options[step===2?1:2];
      opt.textContent=key+" · "+fmt(step*s.result.grid.sample_m," m");
    }
    showPicture(s);
  }
  function setPicture(s,data){
    const input=el("opacity"),label=el("preview");
    if(!s.customOpacity){
      input.value=data?45:85;
      frame.setOpacity(Number(input.value)/100);
    }
    frame.picture(data?.valid?data.image:null,Number(el("intensity").value)/100);
    el("blend").hidden=!data?.valid;
    el("density").disabled=busy(s)||!el("scene").value;
    el("sample").hidden=true;
    label.textContent=data?(data.valid?
      `原图取样约 ${fmt(data.sample_m," m")} · 有值 ${data.valid.toLocaleString()} / ${data.n.toLocaleString()} 点 · 逐景拉伸，未剔除遮挡。改变预览密度不改变统计。`:
      "原图在这些位置没有可显示的像元，可能在像幅外、缺测或无法投影。可加密取样。"):
      "选择原图或点击下方像对查看位置。分析图层按本次复核的采样块显示。";
    label.classList.remove("error");
  }
  function showPicture(s,read=false){
    if(!live(s)||!s.result||!frame)return;
    const scene=el("scene").value,level=el("density").value;
    if(!scene){setPicture(s,null);return;}
    const step=level==="sample"?s.result.cells.step:level==="medium"?2:1;
    const pic=s.pictures.get(scene+"-"+step);
    if(pic){setPicture(s,pic);return;}
    if(busy(s))return;
    setPicture(s,null);
    if(read||level==="sample")return fetchPicture(s,scene,level);
    el("sample").hidden=false;
    el("preview").textContent="点击“读取原图”，按当前相机和地形在研究区逐点取样。可随时停止。";
  }
  async function fetchPicture(s,scene,level){
    const job=++s.job,previous=el("feedback").textContent,warning=el("feedback").classList.contains("error");
    ++serial;s.running=true;s.imaging=true;s.stopping=false;s.jobId=null;
    refresh(s);el("progress").removeAttribute("value");
    info("正在读取 "+scene+" 的原图取样…");
    el("preview").textContent="按本次复核的地形与相机回查原图，预览仅供显示。";
    s.timer=setTimeout(()=>poll(s,job),200);
    try{
      const data=await api(base(s)+"-image","POST",{token:s.result.token,scene,level});
      if(!live(s)||job!==s.job)return;
      storePicture(s,data);
      setPicture(s,data);
    }catch(e){
      if(live(s)&&job===s.job){
        el("preview").textContent=s.stopping?"已停止读取，可重试或切换其他影像。":e.message;
        el("preview").classList.toggle("error",!s.stopping);
        el("sample").hidden=false;
      }
    }finally{
      if(live(s)&&job===s.job){
        clearTimeout(s.timer);s.running=s.stopping=s.imaging=false;
        info(previous,warning);refresh(s);
        if(s.closing)close();
      }
    }
  }
  function display(s,layers,row=null,pictures=[]){
    const r=s.result||{region:current.region};
    const visible=row?["expected","usablePair","weak","unknown","blocked"]:["expected","usablePair","thin","unknown","weak","gap","rejected","poor","blocked"];
    const view=frame?.map.map.getView();
    const centre=view?.getCenter(),resolution=view?.getResolution();
    frame?.dispose();frame=null;
    frame=window.effectiveUI.makeMap(el("map"),el("layers"),{grid:r.grid,region:r.region,layers},[],visible,Number(el("opacity").value)/100);
    if(centre&&resolution){
      frame.map.map.getView().setCenter(centre);frame.map.map.getView().setResolution(resolution);
    }
    setupPicture(s,pictures);
    el("overview").hidden=!row;
    el("alpha").hidden=!s.result;
    el("caption").textContent=row?names(row):s.result?"组合覆盖":"研究区";
    if(!s.result){
      el("layers").append(note("蓝线为保存的研究区。按月球等面积网格取样，内环及外围连接区不计入覆盖。"));
    }
  }
  function overview(s){
    if(!live(s))return;
    ++serial;s.focus=null;
    display(s,s.result.layers);rows(s);
    const {areas:a,options:o,reachable,gap}=s.result;
    const suffix=o.visibility_m?` · 局部通视 ${o.visibility_m} m`:" · 未检查地形遮挡";
    el("summary").replaceChildren(note(`全部通过条件的像对最多覆盖 ${pct(reachable)} · 最大连续缺口 ${targetsUI.area(gap.largest_gap_m2)}（含未知与次数不足）${suffix}`));
    const causes=[["次数不足",a.thin],["低于单对面积门槛",a.rejected],["测高条件弱",a.weak],["局部遮挡",a.blocked],["成像条件不足",a.poor],["无共同样本",a.gap]];
    const active=causes.filter(([,value])=>value>0).map(([name,value])=>name+" "+pct(value));
    if(active.length)el("summary").append(note(active.join(" · ")));
  }
  async function focus(s,row){
    if(!live(s)||busy(s))return;
    const ticket=++serial;
    try{
      const v=await api(base(s)+"-map","POST",{key:row.key,token:s.result.token});
      if(!live(s)||ticket!==serial)return;
      s.focus=row.key;
      display(s,v.layers,row,v.pictures);rows(s);
      const group=s.result.groups.find(g=>g.key===row.key);
      const notes=[note(`共同有效 ${pct(row.valid)} · 对比度 ${pct(row.signal)} · 纹理 ${pct(row.texture)} · 通过 ${pct(row.expected)} · 待核验 ${pct(row.unknown)}`),
        note(`交会角 ${fmt(row.angle?.min)}–${fmt(row.angle?.max,"°")} · 分辨率比 ${fmt(med(row,"ratio"))} · 较粗 GSD ${fmt(med(row,"gsd")," m/px")} · 高程 σ P90 ${fmt(row.sigma?.p90," m")}`)];
      if(row.weak||row.blocked)notes.push(note(`交会角不合格 ${pct(row.angle_fail)} · 尺度不合格 ${pct(row.scale_fail)} · 遮挡 ${pct(row.blocked)}，原因可能重叠。`));
      if(group)notes.push(note(`按推荐顺序新增 ${pct(group.gain)} · 独立贡献 ${pct(group.exclusive)}`+(group.shared.length?" · 与其他像对共用观测 "+group.shared.join("、"):"")));
      el("summary").replaceChildren(...notes);
      el("results").scrollTop=0;
    }catch(e){if(live(s)&&ticket===serial)message(e.message,true);}
  }
  const columns=[["key","像对"],["valid","共同有效"],["texture","共同纹理"],["angle","交会角"],["sigma","高程 σ m"],["expected","通过面积"],["status","选择"]];
  function sortValue(r,key){
    if(key==="status")return r.chosen?0:r.status==="eligible"?1:2;
    return key==="angle"||key==="sigma"?med(r,key):r[key];
  }
  function choose(s,key,value){
    s.locked.delete(key);s.excluded.delete(key);
    if(value)s[value].add(key);
    changes(s);
  }
  function rows(s){
    if(!s.result)return;
    const head=node("tr"),table=el("pairs"),filter=el("filter").value;
    const test={all:()=>true,chosen:r=>r.chosen,previous:r=>r.previous,manual:r=>s.locked.has(r.key)||s.excluded.has(r.key)};
    const items=s.result.candidates.filter(test[filter]||((r)=>r.status===filter));
    for(const [key,title] of columns){
      const th=node("th"),active=key===s.sort;
      const sort=button(title+" "+(active?(s.asc?"↑":"↓"):"↕"),()=>{
        s.asc=active?!s.asc:["key","sigma","status"].includes(key);s.sort=key;s.page=0;rows(s);
      });
      th.setAttribute("aria-sort",active?s.asc?"ascending":"descending":"none");
      th.append(sort);head.append(th);
    }
    table.tHead.replaceChildren(head);
    items.sort((a,b)=>{
      const x=sortValue(a,s.sort),y=sortValue(b,s.sort);
      if(x==null||y==null)return (x==null)-(y==null);
      return (s.asc?1:-1)*(x>y?1:x<y?-1:0)||b.expected-a.expected||a.key.localeCompare(b.key);
    });
    const per=30,end=Math.max(1,Math.ceil(items.length/per));
    s.page=Math.min(s.page,end-1);
    el("count").textContent=`${items.length} 对 · ${s.page+1} / ${end} 页`;
    el("prev").disabled=!s.page;el("next").disabled=s.page>=end-1;
    const body=table.tBodies[0];body.replaceChildren();
    for(const row of items.slice(s.page*per,(s.page+1)*per)){
      const tr=node("tr"),id=node("td"),state=node("td"),select=node("select");
      tr.classList.toggle("pr-current",s.focus===row.key);
      if(row.chosen)tr.classList.add("pr-chosen");
      tr.dataset.key=row.key;
      const link=button(row.scenes.join("\n"),()=>focus(s,row));link.className="pr-link";
      link.title="查看本对在研究区的位置、成像及几何条件";
      id.append(link,node("small",(row.sensor==="nac"?"NAC":"ShadowCam")+(row.previous?" · 上次选片":"")));
      tr.append(id,node("td",pct(row.valid)),node("td",pct(row.texture)),node("td",fmt(med(row,"angle"),"°")),node("td",fmt(med(row,"sigma"))),node("td",pct(row.expected)));
      select.setAttribute("aria-label",names(row)+" · 选择方式");select.dataset.choice=row.key;
      for(const [key,title] of [["","自动"],["locked","锁定"],["excluded","排除"]]){
        const opt=node("option",title);opt.value=key;
        opt.disabled=key==="locked"&&row.status!=="eligible"&&row.status!=="excluded";
        select.append(opt);
      }
      select.value=s.locked.has(row.key)?"locked":s.excluded.has(row.key)?"excluded":"";
      select.disabled=busy(s);
      select.onchange=()=>{choose(s,row.key,select.value);if(filter==="manual")rows(s);};
      state.append(node("small",row.chosen?"✓ 已推荐":labels[row.status]),select);
      tr.append(state);body.append(tr);
    }
    if(!items.length){
      const tr=node("tr"),td=node("td","此筛选下没有像对，请切回全部像对。","muted");
      td.colSpan=columns.length;tr.append(td);body.append(tr);
    }
  }
  function section(parent,title,open=false){
    const box=node("details");box.append(node("summary",title));box.open=open;parent.append(box);return box;
  }
  function table(box,head,data){
    const wrap=node("div",undefined,"pr-scroll"),list=node("table"),line=node("tr");
    for(const text of head)line.append(node("th",text));
    list.createTHead().append(line);
    const body=list.createTBody();
    for(const row of data){
      const tr=node("tr");
      for(const v of row){const td=node("td");td.append(v);tr.append(td);}
      body.append(tr);
    }
    wrap.append(list);box.append(wrap);
  }
  function restoreStandby(s){
    const available=s.result.alternatives;
    const prior=s.recalled??(s.standby?[...s.standby.values()]:null);
    s.recalled=null;s.standby=new Map();s.updateStandby=null;
    if(s.initial)return;
    const existing=s.solution.batch||[];
    const pairKey=(a,b)=>JSON.stringify([a,b].sort());
    const keys=new Map(s.result.candidates.map(c=>[pairKey(c.left,c.right),c.key]));
    const requested=prior||existing.flatMap(g=>{
      const p=existing[g.backup_for];
      return p?[{pair:keys.get(pairKey(g.left,g.right)),primary:keys.get(pairKey(p.left,p.right)),below:g.backup_below}]:[];
    });
    if(!prior&&!existing.length){
      for(const group of available)for(const a of group.alternatives)
        if(a.prior_below!=null)requested.push({primary:group.key,pair:a.key,below:a.prior_below});
    }
    s.dropped=0;
    for(const item of requested){
      const group=available.find(g=>g.key===item.primary);
      if(!group?.alternatives.some(a=>a.key===item.pair)){s.dropped++;continue;}
      s.standby.set(item.pair,item);
    }
  }
  function details(s){
    const r=s.result,o=r.options,parent=el("details");
    parent.replaceChildren();
    if(r.before){
      const old=r.before,box=section(parent,`与本地内嵌相机 ${old.hash.slice(0,8)} 对照 · ${old.pairs.length} 对`,true);
      box.append(note(`同批底片，原预计覆盖 ${pct(old.coverage)}，最低 ${old.repeat} 对。`+
        (old.terrain_equal&&old.settings_equal?"两次采用相同地形和复核条件。":"复核条件或地形有变化，请分别解读。")));
      if(old.pairs.length)table(box,["原推荐组合","原预估","原交会角","现预估","现交会角","当前选择"],
        old.pairs.map(v=>[names(v),pct(v.estimated),fmt(v.angle,"°"),pct(v.current),fmt(v.after,"°"),v.chosen?"保留":"未选"]));
    }
    if(r.prior){
      const old=r.prior;
      const prior=section(parent,`与在线选片 v${old.version} 对照 · ${old.pairs.length} 对`);
      prior.append(note(`在线方案覆盖 ${pct(old.coverage)}，至少 ${old.repeat} 对。这里按同一机位核对，原图取样、误差假设、门槛等可能不同。`));
      table(prior,["线上已选","原预计","原交会角","当前通过","本次状态"],old.pairs.map(row=>[
        names(row),pct(row.coverage),fmt(row.angle,"°"),pct(row.current),labels[row.status]]));
    }
    if(r.prior?.backups?.length){
      const previous=section(parent,"上次在线备用 · "+r.prior.backups.length+" 对",true);
      table(previous,["主对","备用","当前通过","本次复核"],r.prior.backups.map(b=>{
        const retained=r.alternatives.some(group=>group.alternatives.some(a=>a.prior_below!=null&&
          b.scenes.every(k=>a.scenes.includes(k))));
        return [b.primary,names(b),pct(b.current),b.chosen?"已成为主对":b.status!=="eligible"?labels[b.status]:
          retained?"可作备用":"主对已变或缺少对应覆盖"];
      }));
    }
    if(s.dropped)parent.append(node("p",s.dropped+" 对原备用无法按当前主对和覆盖范围带入，请重新选择。","prod-gap"));
    if(r.groups.length){
      const counts=section(parent,"共景与重复覆盖 · 无共景时达到次数要求 "+pct(r.support.sufficient));
      counts.append(note("总像对次数较无共景次数多的区域 "+pct(r.support.shared)+"。其中依赖共景才达到门槛的区域 "+pct(r.areas.sharedRisk)+"。同一像对内不允许同次观测。"));
      for(const [k,title] of [["pairs","不同观测对"],["observations","不同观测"],["disjoint","最多无共景对"]]){
        counts.append(note(title+" · "+Object.entries(r.support[k]).map(([n,a])=>n+" 次 "+pct(a)).join("，")));
      }
      counts.append(note("无共景仍可能受相同地形和相机系统误差影响，以上只表示影像使用关系。"));
      const chosen=section(parent,"推荐顺序与每对贡献");
      table(chosen,["像对","通过","累计新增","独立贡献","共用观测"],r.groups.map(g=>[
        names(g),pct(g.coverage),pct(g.gain),pct(g.exclusive),g.shared.join("、")||"无"]));
      chosen.append(note("新增按推荐顺序计算。独立贡献表示移除这一对后，满足次数要求的覆盖率损失。"));
    }
    if(r.alternatives.length){
      const alt=section(parent,"备用组合 · 按可恢复范围比较",!!s.standby.size);
      const fields=[];
      if(!s.initial)alt.append(note("备用不计入主对的预计覆盖。设置主对 DEM 有值比例门槛，0 表示只在主对失败时启用。"));
      s.updateStandby=()=>{
        for(const f of fields){
          const active=s.standby.get(f.key);
          f.input.checked=active?.primary===f.parent;
          f.input.disabled=busy(s)||s.changed||!!active&&!f.input.checked;
          f.field.hidden=!f.input.checked;
          f.below.disabled=busy(s)||s.changed||!f.input.checked;
        }
      };
      for(const group of r.alternatives){
        alt.append(node("strong",group.key+" · 独占 "+pct(group.critical_percent)));
        for(const v of group.alternatives){
          const line=node("div",undefined,"ef-row");
          line.append(node("span",names(v)+" · 可替代 "+pct(v.replace_percent)+(v.shared.length?" · 共用观测":" · 无共景")),
            button("改选并复核",()=>{
              if(busy(s))return;
              choose(s,group.key,"excluded");choose(s,v.key,"locked");rows(s);form.requestSubmit();
            }));
          if(!s.initial){
            const input=node("input"),below=node("input"),field=node("label","主对低于 %"),label=node("label",undefined,"check");
            const kept=s.standby.get(v.key);
            input.type="checkbox";input.dataset.standby=v.key;input.setAttribute("aria-label","用 "+names(v)+" 备用 · "+group.key);
            label.append(input,v.prior_below!=null?"保留在线备用":"留作备用");
            Object.assign(below,{type:"number",min:0,max:100,step:"any",value:kept?.primary===group.key?kept.below:v.prior_below??0});
            field.className="sm-standby";field.append(below);line.append(label,field);
            fields.push({key:v.key,parent:group.key,input,below,field});
            input.onchange=below.oninput=()=>{
              if(busy(s)||s.changed)return;
              if(input.checked)s.standby.set(v.key,{pair:v.key,primary:group.key,below:below.valueAsNumber});
              else s.standby.delete(v.key);
              refresh(s);
            };
          }
          window.selectionUI.outageDetails(line,v);
          alt.append(line);
        }
      }
    }
    const images=section(parent,`逐景成像和往返检查 · ${r.images.length} 景`);
    table(images,["机位","有效","对比度","纹理","待核验","遮挡","往返 P90","独立贡献"],r.images.map(i=>[
      button(i.scene,()=>{
        if(busy(s))return;
        overview(s);el("scene").value=i.scene;
        el("results").scrollTop=0;showPicture(s);
      }),pct(i.valid),pct(i.signal),pct(i.texture),pct(i.unknown),o.visibility_m?pct(i.blocked):"未查",fmt(i.roundtrip?.p90," m"),pct(i.exclusive)]));
    images.append(note("往返距离为反投视线到地形采样点的偏离，用于发现几何接口和定位异常。"));
    const basis=section(parent,"取样依据与精度适用范围");
    describe(basis,r);
    basis.append(note(`地形支持 ${r.surface.support} / ${r.cells.samples} 个取样位置。有效高程 ${fmt(r.surface.min_m)}–${fmt(r.surface.max_m," m")}。`),
      note("底片按推扫相机投影和反查，在原分辨率小窗检查特殊值、局部对比度和纹理。两景分别取样并求交集。每个采样点按所在区块实际落入研究区的面积计权。"),
      note("高程误差按各相机的投影导数传播。假设各景、各轴独立且同方差，未建模姿态系统误差、共同控制偏差和错配。误差估计仅用于选片。"),
      note("同一曝光的 NAC 左右条带按位置去重。共用观测的像对可能有相关误差。实际匹配、三维支撑及绝对精度需要另行检验。"));
  }
  function evidence(e,expanded=false){
    const box=node("div",undefined,"pr-actual");
    const observed=e.observed,o=e.settings;
    box.append(node("strong",observed?"选片预估与融合实算":"选片预估 · "+e.hash.slice(0,8)));
    const metrics=node("div",undefined,"pr-metrics");
    const item=(label,value)=>{
      const block=node("div");block.append(node("span",label),node("b",pct(value)));metrics.append(block);
    };
    if(e.online)item("在线估算 · v"+e.online.version,e.online.coverage);
    if(e.preflight)item("内嵌相机 ≥ "+e.preflight.repeat+" 对",e.preflight.coverage);
    item((e.subset?"原组合预估":"平差后预估")+" ≥ "+o.repeat+" 对",e.predicted);
    if(observed){
      item("纯立体 ≥ 1 对",observed.stereo_percent);
      if(o.repeat>1){
        item("纯立体 ≥ "+o.repeat+" 对",observed.repeat_percent);
        item("互不共景 ≥ "+o.repeat+" 对",observed.disjoint_percent);
      }else if(e.pairs.length>1){
        item("纯立体 ≥ 2 对",observed.multiple_percent);
        item("互不共景 ≥ 2 对",observed.disjoint_multiple_percent);
      }
      item("最终完整率",observed.complete_percent);
    }else item("预估中待核验",e.unknown);
    box.append(metrics);
    if(e.subset||e.rematched||e.target_changed){
      const changes=[e.subset?`只采用原 ${e.original_count} 对中的 ${e.pairs.length} 对`:"",
        e.rematched?"已局部重匹配":"",e.target_changed?"生产目标已改变":""].filter(Boolean);
      box.append(node("p",changes.join("，")+"。原组合预估仅供追溯。","prod-gap"));
    }
    const more=node("details");more.open=expanded;
    more.append(node("summary","预估条件与统计范围"),
      note(`原定格距 ${o.spacing} m · 交会角 ${o.min_angle}–${o.max_angle}° · ${methods[o.mask]} · 每块约 ${fmt(e.block_m)} m · ${e.samples} 个样点。`),
      note(o.rmse==null?"未指定高程误差目标，仅估算可用像对区域。":
        `目标高程 RMSE ${o.rmse} m · 假设各景每轴像点误差 ${o.pixel_sigma} px、位置误差 ${o.position_sigma} m。`));
    if(e.preflight){
      const b=e.preflight;
      more.append(note(`本地预检 ${b.hash.slice(0,8)} 与本次使用同一批底片。`+
        (b.settings_equal&&b.terrain_equal?"地形和复核条件相同，推荐组合可能不同。":"地形或复核条件有变化，覆盖率差异不能只归因于平差。")));
    }
    if(e.pairs.some(p=>p.primary))more.append(note("主方案预估不含备用，对照实算含已成功执行且被采用的备用对。"));
    if(e.online)more.append(note(`在线选片以当时的估计条件和至少 ${e.online.repeat} 对为准，组合与采样口径可能不同。`));
    more.append(note("预估按研究区等面积采样，实算按成果网格。格网有值与直接落点分列，补缺只计完整率。独立绝对精度仍须检验。"));
    if(observed)more.append(note(`以研究区为分母，纯立体直接落点 ${pct(observed.direct_percent)} · 局部插值 ${pct(observed.interpolation_percent)} · LOLA 补缺 ${pct(observed.lola_percent)}。`));
    box.append(more);return box;
  }
  function describe(parent,r){
    const box=node("div",undefined,"pr-evidence"),o=r.options;
    box.append(node("strong","平差后复核 · "+(r.hash?r.hash.slice(0,8)+" · ":"")+methods[o.mask]+" · 预计通过 "+pct(r.coverage)),
      note(`${r.groups.length} 对 / ${r.unique} 景 · 至少 ${o.repeat} 对 · 格距 ${o.spacing} m · 交会角 ${o.min_angle}–${o.max_angle}° · 取样块约 ${fmt(r.cells.block_m," m")}`),
      note(r.surface.label+(r.surface.pixel_m?" · 地形格距约 "+fmt(r.surface.pixel_m," m"):" · 等高面假设")+
        (o.visibility_m?" · 局部通视 "+o.visibility_m+" m":" · 未查地形遮挡")));
    if(r.support)box.append(note("若要求各对不共用观测，预计满足次数的区域 "+pct(r.support.sufficient)+"。"));
    if(o.pixel_sigma!=null&&o.position_sigma!=null)
      box.append(note(`假设每景像点误差 ${o.pixel_sigma} px、位置误差 ${o.position_sigma} m${o.rmse!=null?" · 高程 RMSE 目标 "+o.rmse+" m":""}。`));
    box.append(note("复核为局部取样估算，实际立体覆盖和独立高程检验另报。"));
    parent.append(box);
  }
  function render(s){
    const r=s.result;
    el("data").hidden=el("stats").hidden=false;
    el("stats").replaceChildren();
    for(const [title,v] of [[r.options.rmse?"预计达标":"预计通过",pct(r.coverage)],["推荐组合",`${r.groups.length} 对 / ${r.unique} 景`],
      ["待核验",pct(r.areas.unknown)],["取样块",fmt(r.cells.block_m," m")]]){
      const box=node("div");box.append(node("small",title),node("strong",v));el("stats").append(box);
    }
    info(`${r.candidates.length} 对中 ${r.eligible} 对通过门槛 · ${r.cells.samples} 个取样点 · 复用 ${r.reused} 景`+
      (r.surface.kind==="height"?" · 已用等高面假设":""));
    s.pictures=new Map();
    el("filter").value="all";s.page=0;overview(s);details(s);
    if(r.missing_assumptions)message("缺少误差依据。请填写两项标准差，或清空高程目标后仅核对几何。",true);
    else if(!r.groups.length)message(r.areas.weak?"没有通过条件的组合。查看橙色区域，优先补选视向差异更大的影像。":
      "没有可用像对。请核对共同纹理、地形、已排除项和面积要求。",true);
    else if(s.initial)message("保存时保留全部相机及桥接候选，推荐像对加入优先匹配。构网和平差后请用相机解再次复核。");
    else if(r.groups.length>128)message("推荐超过 128 对，请缩小范围或调整要求。",true);
    else message((r.satisfied?"预计达到当前覆盖目标。":"预计仍有缺口，可补选后重算。")+"带入只更新分组和格距，不会开始运行。");
    el("results").scrollTop=0;
  }
  async function poll(s,job){
    if(!live(s)||job!==s.job||!s.running)return;
    try{
      const state=await api(base(s));
      if(!live(s)||job!==s.job||!s.running)return;
      if(state.running){
        s.jobId=state.id;
        const suffix=state.total?` · ${state.completed} / ${state.total}`:"";
        info(s.stopping?"正在停止，等待当前操作安全退出…":state.stage+suffix);
        const bar=el("progress");
        if(state.total){bar.max=state.total;bar.value=state.completed;}else bar.removeAttribute("value");
        if(s.stopping&&!state.stopping)await api(base(s),"POST",{stop:state.id});
      }
    }catch(e){if(live(s)&&job===s.job&&s.running)message(e.message,true);}
    if(live(s)&&s.running&&job===s.job)s.timer=setTimeout(()=>poll(s,job),500);
  }
  function sightIssue(s,issue){
    const field=el("visibility_m");
    const choice=(label,value)=>{
      const b=button(label,()=>{
        if(!live(s)||busy(s))return;
        if(value!=null){
          field.value=String(value);changes(s);
          info("局部通视"+(value?("距离已改为 "+value+" 米"):"检查已关闭")+"。请核对条件后重新复核。");
        }
        el("terrain").open=true;
        field.scrollIntoView({block:"center"});field.focus();field.select();
      });
      b.className="pr-sight";el("feedback").append(" ",b);
    };
    if(issue.distance>0)choice("改为 "+issue.distance+" 米",issue.distance);
    choice("修改通视距离",null);
    choice("关闭遮挡检查",0);
  }
  async function review(s){
    if(!live(s)||busy(s))return;
    const body=read(s),job=++s.job;
    el("history-box").hidden=true;
    ++serial;s.running=true;s.changed=true;s.stopping=false;s.jobId=null;
    refresh(s);message("复核只读相机副本与本地原图。点击停止后可重试。");
    el("progress").removeAttribute("value");
    el("results").scrollTop=0;
    info("正在核对生产目标、相机版本和地形…");
    s.timer=setTimeout(()=>poll(s,job),200);
    try{
      const result=await api(base(s),"POST",body);
      if(!live(s)||job!==s.job)return;
      s.result=result;s.changed=false;
      restoreStandby(s);
      s.solution.preferences={revision:s.revision,options:result.options};
      render(s);
    }catch(e){
      if(live(s)&&job===s.job){
        info(e.message,!s.stopping);
        if(e.sight_issue)sightIssue(s,e.sight_issue);
        message(s.result?"下方保留上次结果，需再次复核才能带入。":"原有像对分组保留。请调整条件后重新复核。");
      }
    }finally{
      if(live(s)&&job===s.job){
        clearTimeout(s.timer);s.running=false;s.stopping=false;refresh(s);
        if(s.closing)close();
      }
    }
  }
  async function apply(s){
    if(!live(s)||busy(s)||!s.result||s.changed||el("apply").disabled)return;
    const backups=[...s.standby.values()];
    if(!s.initial&&s.solution.batch.length&&!confirm(`将当前 ${s.solution.batch.length} 对（含备用）替换为 ${s.result.groups.length} 个主对、${backups.length} 个备用对，格距设为 ${s.result.options.spacing} m。已有运行保留。继续吗？`))return;
    s.saving=true;refresh(s);
    try{
      const receipt=await api(base(s)+"-apply","POST",{token:s.result.token,...(backups.length?{backups}:{})});
      if(!live(s))return;
      if(s.initial){
        const ids=receipt.ids;
        const links=receipt.pairs.map(p=>`${ids.indexOf(p.left)+1}-${ids.indexOf(p.right)+1}`);
        close();
        if(links.length)s.callback({ids,links});
        else status("已保存检查记录。未推荐像对，原选择保留。");
      }else{
        s.callback(receipt);
        close();
      }
    }catch(e){if(live(s))message(e.message,true);else fail(e);}
    finally{if(live(s)){s.saving=false;refresh(s);}}
  }
  function stop(s){
    if(!live(s)||!s.running||s.stopping)return;
    s.stopping=true;refresh(s);
    if(s.jobId)api(base(s),"POST",{stop:s.jobId}).catch(e=>{if(live(s))message(e.message,true);});
  }
  function close(){
    ++serial;
    if(session){
      clearTimeout(session.timer);
      if(session.running&&session.jobId)api(base(session),"POST",{stop:session.jobId}).catch(()=>{});
      session=null;
    }
    frame?.dispose();frame=null;
    if(dialog.open)dialog.close();
  }
  function requestClose(){
    if(!session||session.saving)return;
    if(session.running){
      session.closing=true;stop(session);message("正在停止复核，结束后关闭。");
    }else close();
  }
  async function history(s){
    const box=el("history-box");
    if(!box.hidden){box.hidden=true;return;}
    const {binding,ids,revision,target_version}=read(s);
    s.loadingHistory=true;refresh(s);
    try{
      const data=await api(base(s)+"-saved","POST",{...(s.initial?{initial:true}:{binding}),ids,revision,target_version});
      if(!live(s)||busy(s))return;
      box.hidden=false;box.replaceChildren();
      for(const text of data.issues)box.append(node("p",text,"error"));
      if(!data.items.length)box.append(note("这组相机还没有保存过复核。请确认所选影像及顺序与上次相同。"));
      else{
        const select=node("select"),detail=node("div"),load=button("恢复这些条件",()=>{
          const item=data.items[Number(select.value)];
          if(busy(s)||!item.current)return;
          for(const k of [...fields,...textFields])el(k).value=item.settings[k]??"";
          s.locked=new Set(item.settings.locked);s.excluded=new Set(item.settings.excluded);
          s.recalled=(item.backups||[]).map(v=>({pair:v.key,primary:v.primary,below:v.below}));
          changes(s);rows(s);box.hidden=true;
          message("已载入复核条件和锁定项。请重新复核，确认当前影像和版本。");
        });
        load.id="pr-recall";
        select.setAttribute("aria-label","选择一份历史复核");
        data.items.forEach((item,i)=>{
          const opt=node("option",new Date(item.modified).toLocaleString("zh-CN",{hour12:false})+" · "+item.hash.slice(0,8)+" · "+item.groups.length+" 对 · "+pct(item.coverage));
          opt.value=String(i);select.append(opt);
        });
        select.onchange=()=>{
          const item=data.items[Number(select.value)],opts=item.settings;
          detail.replaceChildren(note(`任务 v${item.revision} · ${item.surface} · 格距 ${opts.spacing} m · 至少 ${opts.repeat} 对 · ${methods[opts.mask]} · 交会角 ${opts.min_angle}–${opts.max_angle}°`),
            note(item.groups.join("、")));
          if(item.backups?.length)detail.append(note("备用 "+item.backups.map(b=>b.key+" → "+b.primary+" · "+b.below+"%").join("、")));
          load.disabled=!item.current;
          if(!item.current)detail.append(note("任务、研究区或生产目标已变更，仅供对照。"));
        };
        select.onchange();box.append(select,detail,load);
      }
      box.append(button("收起记录",()=>{box.hidden=true;}));
      el("results").scrollTop=0;
    }catch(e){if(live(s))message(e.message,true);}
    finally{if(live(s)){s.loadingHistory=false;refresh(s);}}
  }
  function open(solution,callback){
    el("history-box").hidden=true;
    close();form.reset();
    const target=window.targetsUI.saved(),last=solution.preferences;
    const prefs=last?.revision===current.revision?last.options:null;
    const s=session={task:current.id,revision:current.revision,target,solution,callback,initial:!!solution.initial,locked:new Set(prefs?.locked),
      excluded:new Set(prefs?.excluded),job:0,focus:null,running:false,saving:false,changed:false,page:0,sort:"status",asc:true};
    el("confirm-box").hidden=!(s.initial&&solution.confirm);
    el("confirm").required=!el("confirm-box").hidden;
    el("confirm").checked=false;
    el("title").textContent=s.initial?"智能选片 · 本地相机":"智能选片 · 平差后复核";
    el("surface").querySelector('[value="camera"]').textContent=s.initial?"首景相机的形状面":"平差所用形状面";
    const values=prefs||(s.initial?{spacing:10,surface:current.reference_dem?"reference":"camera"}:{spacing:$("prod-res").value||10});
    for(const key of [...fields,...textFields])if(key in values)el(key).value=values[key]??"";
    for(const [key,src] of Object.entries(settings)){
      el(key).readOnly=!!target;
      if(target)el(key).value=target.settings[src]??"";
    }
    const reference=el("surface").querySelector('[value="reference"]');
    reference.disabled=!current.reference_dem;
    if(reference.disabled&&el("surface").value==="reference")el("surface").value="camera";
    el("goal").textContent=target?"沿用生产目标 v"+target.version:"生产目标";
    el("bound").hidden=!target;
    if(target)el("bound").textContent="如需调整，请到影像处理修改生产目标。"+
      (target.settings.max_gap_m2!=null?"最大连续缺口 "+targetsUI.area(target.settings.max_gap_m2):"");
    const n=solution.cameras.filter(v=>v.sensor==="nac").length,m=solution.cameras.length-n;
    el("source").textContent=(s.initial?"CUB 内嵌相机":"相机 "+solution.ref.id.slice(0,8))+" · "+[n?"NAC "+n+" 景":"",m?"ShadowCam "+m+" 景":""].filter(Boolean).join(" · ");
    el("stats").hidden=el("data").hidden=true;
    el("opacity").value=85;el("intensity").value=100;
    el("summary").replaceChildren(node("strong",s.initial?"按每景 CUB 内嵌相机估算，未应用外部平移文件":"使用平差后的真实相机重新组对"),
      note("逐景取原图小窗，复核共同成像、交会角和局部分辨率。只在同一传感器的不同观测间组对。桥接景和锚景保留在控制网中。"),
      note("调整交会角、格距或锁定像对后可以复用取样。改变地形、采样密度或通视距离会重新读图。"));
    if(s.initial){
      const box=section(el("summary"),"本次输入 · "+solution.cameras.length+" 景",true);
      table(box,["序号","观测","本地文件"],solution.cameras.map((c,j)=>[String(j+1),c.product_id,c.name]));
      box.append(note("首景形状面使用第 1 景相机记录的地形。位置与成像质量由局部取样估算，仍需实际匹配。"));
    }
    el("details").replaceChildren();
    info("复核范围为当前已保存的研究区，包含本组全部相机。");
    message("按左侧条件复核后，可以查看位置、锁定或排除各像对。");
    dialog.showModal();controls(s);display(s,{});
    el("results").scrollTop=0;form.querySelector(".smart-config").scrollTop=0;
  }
  form.oninput=form.onchange=()=>changes(session);
  form.onsubmit=e=>{e.preventDefault();review(session);};
  el("clear").onclick=()=>{session.locked.clear();session.excluded.clear();changes(session);rows(session);};
  el("filter").onchange=()=>{session.page=0;rows(session);};
  el("prev").onclick=()=>{session.page--;rows(session);};
  el("next").onclick=()=>{session.page++;rows(session);};
  el("overview").onclick=()=>overview(session);
  el("fit").onclick=()=>frame?.map.fit("region");
  el("opacity").oninput=()=>{if(session)session.customOpacity=true;frame?.setOpacity(Number(el("opacity").value)/100);};
  el("intensity").oninput=()=>frame?.setPictureOpacity(Number(el("intensity").value)/100);
  el("scene").onchange=el("density").onchange=()=>showPicture(session);
  el("sample").onclick=()=>showPicture(session,true);
  el("swap").onclick=()=>{
    if(!live(session)||busy(session))return;
    const [left,right]=session.sides;
    el("scene").value=el("scene").value===left?right:left;
    showPicture(session);
  };
  el("history").onclick=()=>history(session);
  el("stop").onclick=()=>stop(session);
  el("apply").onclick=()=>apply(session);
  el("close").onclick=requestClose;
  dialog.oncancel=e=>{e.preventDefault();requestClose();};
  async function initial(ids,callback){
    if(!current||dirty||saving)throw Error("请先保存当前任务和研究区。");
    if(!current.region)throw Error("请先到研究区绘制目标范围并保存任务。");
    const task=current.id,revision=current.revision,view=$("workspace").dataset.view;
    const data=await api("tasks/"+task+"/analysis/camera-review-inputs","POST",{ids,revision});
    if(current?.id!==task||revision!==current.revision||view!==$("workspace").dataset.view||dirty||saving)return;
    if(data.issues.length){
      const report=Error(`${data.issues.length} 项需处理。`+data.issues.slice(0,3).map(x=>x.reason).join("。"));
      report.inputs=[...data.issues.map(i=>i.image_id),...data.cameras.map(i=>i.image_id)];throw report;
    }
    if(!(data.cameras.some(a=>data.cameras.some(b=>a.sensor===b.sensor&&a.observation!==b.observation))))
      throw Error("请勾选至少两次同一传感器的不同观测。跨源影像可以直接带入控制网。");
    open({...data,initial:true,fromNetwork:!!ids},callback);
  }
  $("local-camera").onclick=async()=>{
    const trigger=$("local-camera"),info=$("local-camera-hint"),task=current?.id;
    trigger.disabled=true;trigger.dataset.busy="1";info.hidden=true;
    try{
      await initial(undefined,({ids,links})=>window.controlUI.useInputs(ids,links));
    }catch(e){
      if(current?.id!==task||$("workspace").dataset.view!=="input-panel")return;
      info.hidden=false;
      info.replaceChildren(node("span",e.message));
      if(e.inputs?.length)info.append(button("去相机初始化",async()=>{
        try{await window.productionUI.prepareWorkflow("camera",e.inputs,()=>current?.id===task);}
        catch(error){info.firstChild.textContent=error.message;}
      }));
      info.append(button("关闭",()=>{info.hidden=true;}));
    }finally{delete trigger.dataset.busy;trigger.disabled=!!selectionPending;}
  };
  window.cameraReview={open,close,describe,evidence,initial};
})();
