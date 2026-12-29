"use strict";
(() => {
  function install(s,tools){
    const {valid,call,base,el,notify,press,draw,pick,sidebar,compare,tool,fmt}=tools;
    const box=el("issue-panel");
    let seq=0,load=0,drag=null;
    const payload=()=>({version:s.book.version,layer:s.layer.id});
    const primary=()=>s.layer?.role==="product";
    const button=(text,action,id)=>{
      const b=node("button",text);
      b.type="button";b.onclick=action;
      if(id)b.id="rv-"+id;
      return b;
    };
    function hide(){
      seq++;load++;s.issues=s.probeHook=null;s.clearRepair?.();
      if(valid(s))tools.features(s);
      clearBox();
      press(el("gaps"),false);box.hidden=true;box.replaceChildren();
      el("layers").hidden=el("search").hidden=false;
      el("left").querySelector("h3").textContent="运行图层";
    }
    function coords(r,c){
      const g=s.grid,q=g.resolution_m;
      return [g.extent[0]+(c+.5)*q,g.extent[3]-(r+.5)*q];
    }
    function focus(item){
      tool(s,"point");
      const pos=coords(item.row,item.col);
      const [x,y,w,h]=item.bounds||[item.col,item.row,1,1];
      const bottomLeft=coords(y+h+.5,x-1.5),topRight=coords(y-1.5,x+w+.5);
      const res=s.grid.resolution_m;
      s.map.getView().fit([...bottomLeft,...topRight],{padding:[40,30,42,30],minResolution:res*.15});
      pick(s,pos);
    }
    function summary(d){
      const a=d.summary;
      const head=node("div",undefined,"rv-summary");
      const sparse=s.layer.kind==="height_check";
      head.append(node("strong",`${a.clipped?"框选":"全区"} · ${sparse?"无检核值":"缺测"} ${fmt(a.missing)} 格`),
        node("p",`${fmt(a.gap.count)} 个连通区，内部 ${fmt(a.gap.interior)} 个 · 有值风险 ${fmt(a.valid_risk)} 格`));
      if(a.missing_conflicts)head.append(node("p","其中 "+fmt(a.missing_conflicts)+" 格缺测且存在高差冲突，请先逐对复核。","prod-gap"));
      const details=node("details");
      details.append(node("summary","证据和限制"));
      details.append(node("p","按出图范围内的像元中心和四邻域计算。边缘与内部孔洞分开，有值像元也可能需要复查。"));
      details.append(node("p","逐格统计缺口外缘及内环的栅格边长。等效宽取相同投影面积 A 和周长 P 的矩形短边，不代表最窄处或实际跨度。紧凑度为 16A/P²，正方形为 1，狭长或边界曲折时偏低。触边处仅算当前范围。"));
      if(!sparse)details.append(node("p","潜在收益按已有落点、候选、冲突、可显示原值或可由内洞修复补全地形邻域的缺测格去重计数。只表示可复核的规模，不能保证恢复。未计入的格仍可能通过补测恢复。"));
      if(sparse)details.append(node("p","未取到检验值不意味着 DEM 无高程。超限格可能含多个检核点。"));
      if(a.kernel)details.append(node("p",`正射邻域 ${a.kernel} × ${a.kernel} · ${a.kernel_verified?"探测试验核验":"依据历史掩膜推断，尚未实测插值方式"}`));
      else if(Number.isSafeInteger(a.near_missing_height)&&a.near_missing_height>0&&
              a.near_missing_height<=a.totals.unknown&&a.totals.unknown<=a.missing)
        details.append(node("p","原因待核对的 "+a.totals.unknown+" 格中，"+a.near_missing_height+" 格的中心有高程，周围两格内有高程缺口。请核对正射用的地形，不能仅凭距离判定原因。"));
      else if(Object.keys(a.legacy_errors||{}).length)details.append(node("p","现有缺测分布不足以确定实际插值邻域，仅报告已知支撑。"));
      if(a.direct==="cloud")details.append(node("p","直接落点由该版 ASP 点云和月球格网复算。"));
      if(a.direct){
        if(a.direct_unknown)details.append(node("p","有 "+fmt(a.direct_unknown)+" 格落点计数未知，未计为无落点。"));
        details.append(node("p","落点是格网化前的点云证据。缺高程还需检查邻域和处理记录。交会误差只反映内部几何，不能证明外部高程精度。"));
      }
      if(a.spike_step_m)details.append(node("p",`相邻高差超过 ${fmt(a.spike_step_m)} m 时标记，真实陡坡也可能触发。`));
      if(a.missing_evidence?.length){
        const names={source:"主景来源",risk:"配准风险",count:"原值计数"};
        details.append(node("p","历史成果缺少"+a.missing_evidence.map(k=>names[k]).join("、")+"。相关风险未完整评估。"));
      }
      if(a.seam_step)details.append(node("p",`换源相邻像元显示值相差超过 ${a.seam_step} / 255 时提示复核。`));
      if(a.support){
        const p=a.support;
        details.append(node("p",`${p.interior} 个地形内洞，单独恢复支撑合计 ${fmt(p.separate)} 格，同时处理最多 ${fmt(p.combined)} 格。未填入高程，实际正射还需复核。`));
        for(const row of p.gains.slice(0,6))details.append(node("p",`内洞 ${row.hole} · ${row.cells} 格地形 → 最多 ${fmt(row.restored)} 格正射`));
      }
      head.append(details);
      return head;
    }
    function highlight(hit){
      box.querySelectorAll("[data-issue]").forEach(b=>b.setAttribute("aria-current",String(b.dataset.issue===String(hit?.id))));
    }
    function readout(d,result,root){
      const item=result.hit;
      highlight(item);
      if(item&&!el("sites")?.open)box.querySelector(`[data-issue="${item.id}"]`)?.scrollIntoView({block:"nearest"});
      const title=item?"缺口 #"+item.id:result.outside?"当前分析范围外":result.hit_bits?"有值风险":"无已知标记";
      const report=node("section",undefined,"rv-hit");
      report.append(node("h3",title));
      if(item){
        const [,,w,h]=item.bounds;
        const r=s.grid.resolution_m;
        report.append(node("p",`${item.touches?"触边":"内洞"} · ${fmt(item.pixels)} 格 · 外框 ${fmt(w*r)} × ${fmt(h*r)} m`),
          node("p",`等效宽 ${fmt(item.equivalent_width_m,2)} m · 栅格周长 ${fmt(item.perimeter_m,2)} m`),
          node("p",`紧凑度 ${fmt(item.compactness)} · 占外框 ${fmt(item.box_fraction*100,1)}%`),
          node("p",`投影 ${fmt(item.area_m2,2)} m² · 球面约 ${fmt(item.surface_m2,2)} m²`));
        if(s.layer.kind!=="height_check")report.append(node("p","潜在修复收益 · 可复核 "+fmt(item.potential)+" 格，未核实能否恢复。"));
      }
      if(result.direct_count!=null)report.append(node("p","原始点云格内落点 "+fmt(result.direct_count)));
      for(const a of Object.values(d.reasons))if(a.bit&result.hit_bits){
        report.append(node("p",a.title,"rv-reason"),node("p",a.advice));
      }
      if(item&&(item.bits&~result.hit_bits)){
        const rest=Object.values(d.reasons).filter(a=>a.bit&item.bits&~result.hit_bits);
        report.append(node("p","同一缺口内另有 "+rest.map(a=>a.title).join("、"),"muted"));
      }
      if(result.hit_bits&&s.repairHook)s.repairHook(result,report);
      root.prepend(report);
    }
    function showPage(d){
      const list=el("issue-rows");
      list.replaceChildren();
      if(!d.items.length){
        list.append(node("p","区域内没有连续无值区。","muted"));
        return;
      }
      const actions=node("div",undefined,"button-row");
      const prev=button("上页",()=>page(d.page-1)),next=button("下页",()=>page(d.page+1));
      prev.disabled=!d.page;next.disabled=(d.page+1)*d.page_size>=d.total;
      actions.append(prev,node("span",`${d.page+1} / ${Math.ceil(d.total/d.page_size)}`),next);
      if(d.total>d.page_size)list.append(actions);
      for(const item of d.items){
        const metric=s.issues.sort==="gain"?"可复核 "+fmt(item.potential)+" 格":"等效宽 "+fmt(item.equivalent_width_m,2)+" m";
        const b=button(`#${item.id} · ${fmt(item.pixels)} 格 · ${item.touches?"触边":"内洞"} · ${metric}`,()=>focus(item));
        b.dataset.issue=String(item.id);
        b.title=Object.values(d.reasons).filter(v=>item.bits&v.bit).map(v=>v.title).join("、");
        list.append(b);
      }
    }
    async function page(n,gapId=null){
      const index=++load;
      const detail=s.issues.data;
      try{
        const d=await call(s,"issue_page",{...payload(),token:detail.token,sort:s.issues.sort,...(gapId?{gap_id:gapId}:{page:n})});
        if(valid(s)&&index===load&&s.issues?.data===detail){
          showPage(d);el("issue-rows").scrollIntoView({block:"start"});
          if(gapId&&d.hit)focus(d.hit);
        }
      }catch(e){if(valid(s)&&index===load)notify(e.message,true);}
    }

    function clearBox(){
      if(!drag)return;
      s.map?.removeInteraction(drag);
      drag=null;
      s.pickHook=null;
      if(el("issue-box")){
        press(el("issue-box"),false);el("issue-box").textContent="框选";
      }
    }
    function startBox(){
      if(drag){clearBox();notify("已取消框选。");return;}
      tool(s,"point");
      drag=new ol.interaction.DragBox({condition:e=>e.originalEvent.button===0});
      s.map.addInteraction(drag);
      s.pickHook=()=>true;
      press(el("issue-box"),true);el("issue-box").textContent="取消框选";
      const active=drag;
      drag.on("boxend",()=>{
        if(!valid(s)||drag!==active)return;
        const bounds=drag.getGeometry().getExtent().slice();
        clearBox();analyse(bounds);
      });
      notify("按住鼠标左键拖出范围，松开后分析。按 Esc 可取消。");
    }
    function controls(){
      const bar=node("div",undefined,"button-row");
      bar.append(button("全区",()=>analyse(),"issue-all"),
        button("框选",startBox,"issue-box"),
        button("返回图层",exit));
      box.replaceChildren(bar);
      el("left").scrollTop=0;
    }
    const colors={centre:"#ee484f",neighbour:"#ee8a37",conflict:"#f657b7",over:"#f657b7",
      seam:"#f9c340",registration:"#f9c340",inconsistent:"#f9c340",spike:"#f9c340",
      unknown:"#b47bef",outside:"#b47bef",screened:"#b47bef",display:"#b47bef",rejected:"#b47bef",
      no_points:"#b47bef",untested:"#b47bef",spot_failed:"#b47bef"};
    function reviewWindows(d,filter){
      const categories=Object.entries(d.summary.review||{});
      if(!categories.length)return;
      const info=s.issues;
      const panel=node("details"), kind=node("select"), rows=node("div"), text=node("p","","muted");
      panel.id="rv-sites";
      panel.append(node("summary","定位风险区域 · "+categories.length+" 类"),kind,text,rows);
      kind.setAttribute("aria-label","选择复核类别");
      for(const [key,entry] of categories)kind.add(new Option(entry.title+" · "+fmt(entry.pixels)+" 格",key));
      let serial=0,loaded=false;
      const current=()=>valid(s)&&s.issues===info&&panel.isConnected;
      async function show(n,locateId){
        const key=kind.value,description=d.summary.review[key];
        const id=++serial;
        const count=fmt(description.windows);
        const order=description.unit?"按最大幅度排序，缺少数值的排在后面":"按标记格数排序";
        const explain=key==="cross"?"高差为 NAC 减 ShadowCam。代表格取绝对高差最大处，无高差时取首格。整窗按原判定分类。":
          key==="rejected"?"每窗定位缺高程处落点最多的一格。须结合交会误差和格网化参数核查原因。":
          key==="seam"?"按换源边两侧的显示值之差定位，不能据此判断位移。":
          key==="registration"?"数值来自局部接缝两景位移图。无数值时请回查配准依据。":"";
        text.textContent=count+" 个复核区，每区最多 "+description.edge+" × "+description.edge+" 格。"+order+"。"+explain;
        rows.replaceChildren(node("p","正在读取位置…","muted"));
        try{
          const r=await call(s,"issue_page",{...payload(),token:d.token,review:key,page:n});
          if(!current()||id!==serial||r.review!==key)return;
          loaded=true;
          rows.replaceChildren();
          if(r.total>r.page_size){
            const nav=node("div",undefined,"button-row");
            const prev=button("上页",()=>show(r.page-1)),next=button("下页",()=>show(r.page+1));
            prev.disabled=!r.page;next.disabled=(r.page+1)*r.page_size>=r.total;
            nav.append(prev,node("span",(r.page+1)+" / "+Math.ceil(r.total/r.page_size)),next);
            rows.append(nav);
          }
          const names={unknown:"未知",unresolved:"未决",review_nac:"复查 NAC",review_shadowcam:"复查 ShadowCam",
            candidate_nac:"NAC 候选",candidate_shadowcam:"ShadowCam 候选"};
          for(const item of r.items){
            const [x,y,w,h]=item.bounds;
            const group=node("div",undefined,"rv-site");
            let label=(d.summary.clipped?"框内 #"+item.number:key+"-"+item.number)+" · 行 "+item.row+" · 列 "+item.col+" · "+fmt(item.pixels)+" 格";
            if(description.unit)label+=" · "+(item.metric==null?"数值未知":fmt(item.metric,2)+" "+description.unit);
            if(key==="cross")label+=" · 代表格"+(names[item.representative]||"未知")+
              (item.manual?"（已采纳）":"");
            if(key==="registration")label+=({3:" · 位移超限",4:" · 方向不符",8:" · 原窗口位移超限"})[item.code]||"";
            const locate=button(label,()=>{
              if(!current())return;
              clearBox();
              for(const b of rows.querySelectorAll("[data-site]"))b.setAttribute("aria-current",String(b===locate));
              filter(description.overlay_bit||d.reasons[description.reason].bit,key);
              focus(item);
            });
            locate.dataset.site=item.number;
            const isolate=button("框选",()=>{
              if(!current())return;
              clearBox();
              // Inset from pixel edges to avoid expanding the integer window by one due to rounding.
              const bounds=[...coords(y+h-.75,x-.25),...coords(y-.25,x+w-.75)];
              analyse(bounds,key);
              s.map.getView().fit(bounds,{padding:[35,25,35,25],minResolution:s.grid.resolution_m*.15});
            });
            isolate.title="仅分析此处 "+w+" × "+h+" 格，可预演返工";
            isolate.setAttribute("aria-label",isolate.title+" · "+label);
            group.append(locate,isolate);rows.append(group);
            if(item.decisions){
              rows.append(node("p","整窗 · "+Object.entries(item.decisions).filter(([,n])=>n>0)
                .map(([k,n])=>names[k]+" "+fmt(n)+" 格").join("，")+(item.accepted?"。其中已采纳 "+fmt(item.accepted)+" 格。":""),"muted"));
            }
          }
          if(locateId){
            const target=rows.querySelector('[data-site="'+locateId+'"]');
            if(!target)throw Error("未找到复核编号，请核对报告版本。");
            target.click();target.scrollIntoView({block:"nearest"});
          }
        }catch(e){
          if(current()&&id===serial)rows.replaceChildren(node("p",e.message,"error"),button("重试",()=>show(n,locateId)));
        }
      }
      if(!d.summary.clipped){
        const lookup=node("div",undefined,"rv-site"),field=node("input");
        field.id="rv-site-id";field.type="text";field.maxLength=40;
        field.placeholder="复核编号，如 "+categories[0][0]+"-1";
        field.setAttribute("aria-label","报告复核编号");
        const jump=()=>{
          const id=field.value.trim().toLowerCase().match(/^([a-z]+)-([1-9][0-9]*)$/);
          const info=id&&categories.find(([k])=>id[1]===k)?.[1];
          if(!info||Number(id[2])>info.windows){
            notify("请核对本版报告中的类别和编号，或从下方列表选择。",true);field.focus();return;
          }
          kind.value=id[1];
          show(Math.floor((Number(id[2])-1)/info.page_size),Number(id[2]));
        };
        field.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();jump();}};
        lookup.append(field,button("定位",jump,"site-locate"));
        panel.insertBefore(lookup,rows);
      }else panel.insertBefore(node("p","框内按局部结果编号。按报告查找请回全区。","muted"),rows);
      panel.ontoggle=()=>{if(panel.open&&!loaded)show(0);};
      kind.onchange=()=>show(0);
      box.append(panel);
      if(info.category&&d.summary.review[info.category]){
        kind.value=info.category;panel.open=true;
      }
    }
    function render(d){
      const info=s.issues;
      const toggles=node("div",undefined,"button-row");
      const show=button("显示标记",()=>{info.visible=!info.visible;press(show,info.visible);draw(s);},"issue-visible");
      press(show,true);
      const reset=button("全部原因",()=>filter(0),"issue-reset");
      toggles.append(show,reset);
      box.append(summary(d));
      s.repairHook?.(null,box);
      box.append(toggles);
      const reasons=node("div",undefined,"rv-reasons");
      function filter(bit,category=null){
        info.filter=bit;info.visible=true;info.category=category;
        info.updateTarget?.();
        press(show,true);press(reset,!bit);
        for(const b of reasons.children)press(b,+b.dataset.flag===bit);
        draw(s);
      }
      press(reset,!info.filter);
      for(const [k,n] of Object.entries(d.summary.totals)){
        if(!n)continue;
        const reason=d.reasons[k];
        const b=button("",()=>filter(info.filter===reason.bit?0:reason.bit));
        const t=node("span",reason.title);
        b.append(t,node("span",fmt(n)));b.title=reason.advice;
        b.dataset.flag=String(reason.bit);b.style.setProperty("--mark",colors[k]||"#31c8ca");
        press(b,reason.bit===info.filter);reasons.append(b);
        if(k==="conflict"){
          for(const [code,v] of Object.entries(d.summary.review||{})){
            if(!v.overlay_bit)continue;
            const part=button("",()=>info.filter===v.overlay_bit?filter(reason.bit):filter(v.overlay_bit,code));
            part.dataset.flag=String(v.overlay_bit);part.dataset.source=code;
            part.style.setProperty("--mark",colors[k]);part.title="只标出"+v.title+"，再次点击恢复全部高差冲突";
            part.append(node("span",v.title),node("span",fmt(v.pixels)));
            press(part,info.filter===v.overlay_bit);reasons.append(part);
          }
        }
      }
      if(reasons.children.length){
        box.append(reasons,node("p","点原因单独显示。每格可有多个标记，缩小时汇总风险。","muted"));
        if(info.filter&&!info.category)box.append(node("p",info.reason?"已按诊断原因筛选，点全部原因可恢复。":
          "默认隐藏证据不足和无检验样本，点全部原因可显示。","muted"));
      }
      reviewWindows(d,filter);
      if(d.summary.peaks.length){
        const jumps=node("details");
        jumps.append(node("summary","定位高差较大处"));
        for(const a of d.summary.peaks){
          jumps.append(button(`${a.row}, ${a.col} · ${fmt(a.delta,1)} m`,()=>focus(a)));
        }
        box.append(jumps);
      }
      const list=node("div");list.id="rv-issue-rows";
      box.append(node("h4","连续缺口"));
      info.sort="area";
      if(d.total){
        const sort=node("select");
        sort.id="rv-gap-order";sort.setAttribute("aria-label","缺口排序");
        sort.add(new Option("面积从大到小","area"));sort.add(new Option("等效宽从大到小","width"));
        if(d.summary.gap.potential)sort.add(new Option("潜在修复收益优先","gain"));
        sort.onchange=()=>{info.sort=sort.value;page(0);};
        box.append(sort,node("p","等效宽依据实际掩膜的面积与周长。收益仅指有复核依据的格数。","muted"));
      }
      if(d.summary.clipped)box.append(node("p","框内单独编号。按报告编号定位请切换到全区。","muted"));
      else if(d.total){
        const lookup=node("div",undefined,"button-row");
        const id=node("input");
        id.type="number";id.min=1;id.step=1;id.max=d.total;id.required=true;
        id.id="rv-issue-number";id.placeholder="报告缺口编号";
        id.setAttribute("aria-label","全区报告缺口编号");
        const locate=()=>{
          if(id.reportValidity()){
            filter(0);page(0,id.valueAsNumber);
          }
        };
        id.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();locate();}};
        lookup.append(id,button("定位",locate,"issue-locate"));
        box.append(lookup);
      }
      box.append(list);showPage(d);
      s.probeHook=async(res,root)=>{
        const q=s.query;
        try{
          const sort=info.sort;
          const value=await call(s,"issue_page",{...payload(),token:d.token,sort,point:[res.x,res.y]});
          if(valid(s)&&s.query===q&&s.issues===info&&sort===info.sort){
            if(value.hit&&!box.querySelector(`[data-issue="${value.hit.id}"]`)&&value.hit_page!=null){
              load++;showPage(value);
            }
            readout(d,value,root);
            if(el("surface").hidden)el("right").scrollTop=0;
            else root.scrollIntoView({block:"start"});
          }
        }catch(e){if(valid(s)&&s.query===q&&s.issues===info)notify(e.message,true);}
      };
    }
    async function analyse(bounds,category=null,reason=null){
      if(!valid(s)||!s.preset)return;
      if(s.comparing)compare(s,false);
      const id=++seq;load++;
      clearBox();
      const pos=s.point;
      tool(s,"point");
      s.point=pos;tools.features(s);
      if(s.issues){s.issues=s.probeHook=null;tools.features(s);draw(s);}
      el("layers").hidden=el("search").hidden=true;
      el("left").querySelector("h3").textContent="缺口与风险";
      sidebar("left",true);
      press(el("gaps"),true);box.hidden=false;
      controls();
      const status=node("p","按出图范围核对原值和上游证据…","muted");
      box.append(status);
      notify("分析期间可继续查看地图。");
      try{
        const d=await call(s,"issues",{...payload(),bounds});
        if(!valid(s)||id!==seq)return;
        const uncertain=["unverified","untested"].filter(k=>d.summary.totals[k]).reduce((m,k)=>m|d.reasons[k].bit,0);
        const mask=uncertain?Object.values(d.reasons).reduce((m,q)=>m|q.bit,0)&~uncertain:0;
        const target=category&&d.summary.review?.[category];
        const focusBit=reason&&d.summary.totals[reason]?d.reasons[reason]?.bit:0;
        s.issues={data:d,visible:true,filter:target?(target.overlay_bit||d.reasons[target.reason].bit):focusBit||mask,
          category:target?category:null,reason:focusBit?reason:null};
        status.remove();render(d);tools.features(s);draw(s);
        notify("点地图查看单格证据，点左侧缺口编号定位。框选的边界按触边处理。");
        if(s.point)pick(s,s.point);
      }catch(e){
        if(valid(s)&&id===seq){
          status.textContent=e.message;notify(e.message,true);
        }
      }
    }
    function exit(){
      hide();
      tool(s,"point");draw(s);
      el("layers").querySelector('[aria-current="true"]')?.scrollIntoView({block:"nearest"});
    }
    s.restoreIssue=async ({window:win,category,point,info,full,reason})=>{
      if(point&&ol.extent.containsCoordinate(s.grid.extent,point))s.point=point.slice();
      if(full){
        await analyse(undefined,category,reason);
      }else if(win){
        const [x,y,w,h]=win;
        const bounds=[...coords(y+h-.75,x-.25),...coords(y-.25,x+w-.75)];
        s.map.getView().fit(bounds,{padding:[35,25,35,25],minResolution:s.grid.resolution_m*.15});
        await analyse(bounds,category);
        if(valid(s)&&s.issues&&info)notify(info);
      }else if(s.point){
        s.map.getView().setCenter(s.point);s.map.getView().setResolution(s.grid.resolution_m);
        pick(s,s.point);
      }
    };
    s.clearIssueBox=clearBox;
    s.hideIssues=hide;
    s.layerHook=a=>{
      const available=primary()||s.book.layers.some(q=>q.step===a.step&&q.role==="product");
      el("gaps").disabled=!available;
      el("gaps").title=primary()?"核对当前产品的缺测和有值风险":available?"切到本步主产品分析":"请切到主成果图层";
    };
    s.cleanup=hide;
    el("gaps").onclick=async()=>{
      s.xy?.leave();
      if(!box.hidden){exit();return;}
      if(!s.preset)return;
      if(!primary()){
        const product=s.book.layers.find(q=>q.step===s.layer.step&&q.role==="product");
        if(!product)return;
        await tools.select(s,product);
        if(!valid(s)||s.layer!==product)return;
      }
      await analyse();
    };
  }
  window.resultIssues={install};
})();
