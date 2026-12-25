"use strict";
(() => {
  const el = key => $("prod-pair-"+key);
  const button = (text,action) => {
    const b=node("button",text);b.type="button";b.onclick=action;return b;
  };
  function option(select,text,value){
    const opt=node("option",text);opt.value=value;select.append(opt);
  }
  const observation=c=>c.product_id.replace(/[LRS][EC]$/,"");
  const pairKey=(a,b)=>JSON.stringify([a,b].sort());
  const used=rows=>new Set(rows.flatMap(r=>[r.left,r.right]));
  const instrument=c=>c.sensor==="nac"?"NAC":"ShadowCam";
  function compatible(a,b){
    return a&&b&&a.sensor===b.sensor&&a.group===b.group&&observation(a)!==observation(b);
  }
  // 相机初始化会生成新的本地文件 ID。只采用相机标签中的完整观测编号，保留左右片。
  function resolveCamera(item,cameras){
    if(!item.local.available)return;
    const direct=cameras.find(c=>c.image_id===item.local.id);
    if(direct)return direct;
    if(!/^M[0-9]{9,10}[LRS]$/.test(item.scene))return;
    const sensor=item.scene.endsWith("S")?"shadowcam":"nac";
    const matches=cameras.filter(c=>c.sensor===sensor&&c.product_id?.toUpperCase().replace(/[EC]$/,"")===item.scene);
    return matches.length===1?matches[0]:undefined;
  }
  function networkLinks(plan,images){
    if(!plan?.groups||plan.stale||plan.pending?.length||plan.options.mode==="single")return [];
    const indices=new Map(plan.items.map(i=>[i.scene,images.findIndex(v=>v?.id===i.local.id)+1]));
    const links=new Set();
    function link(a,b){
      const i=indices.get(a),j=indices.get(b);
      if(i&&j&&i!==j)links.add([Math.min(i,j),Math.max(i,j)].join("-"));
    }
    for(const g of [...plan.groups,...(plan.backups||[])])link(...g.scenes);
    for(const b of plan.snapshot?.bridges?.possibilities||[])
      if(plan.items.some(i=>i.scene===b.scene&&i.roles.some(r=>["桥接","锚定"].includes(r))))
        for(const k of b.links)link(b.scene,k);
    return [...links];
  }
  function automatic(plan,cameras){
    if(!plan?.groups?.some(g=>g.scenes.length===2))return {added:[]};
    if(plan.stale||plan.historical)return {added:[],reason:"方案已过期，请重新组片。"};
    if(plan.pending?.length)return {added:[],reason:"方案还有 "+plan.pending.length+" 景未关联，请在已应用方案中复核。"};
    const result=importGroups(plan,cameras,[]);
    if(result.reasons.length)return {added:[],reason:"未自动载入完整方案。"+result.reasons[0]};
    return result;
  }
  function importGroups(plan,cameras,existing){
    const byID=new Map(cameras.map(c=>[c.image_id,c]));
    const hits=new Map(plan.items.filter(i=>i.local.available).map(i=>[i.scene,resolveCamera(i,cameras)?.image_id??i.local.id]));
    const rows=existing.slice(),primary=new Map(),reasons=[];
    let duplicate=0,backup=0;
    function add(g,parent){
      const [left,right]=g.scenes.map(id=>hits.get(id));
      const fail=reason=>{reasons.push(g.scenes.join(" ＋ ")+" · "+reason);};
      if(parent===undefined)return fail("主对尚未加入");
      if(!left||!right)return fail("请下载缺项并登记");
      const a=byID.get(left),b=byID.get(right);
      if(!a||!b)return fail("请将两景加入同一版相机解");
      if(!compatible(a,b))return fail("请核对传感器、观测时间和解算组");
      const prev=rows.findIndex(r=>pairKey(left,right)===pairKey(r.left,r.right));
      if(prev!==-1){
        const old=rows[prev];
        if((old.backup_for??null)!==parent||(parent!=null&&old.backup_below!==g.below))
          return fail("已在列表中，保留原来的分组和门槛");
        duplicate++;
        return prev;
      }
      if(rows.length>=128)return fail("超过 128 对，请拆分处理");
      const pair={left,right};
      if(parent!=null){
        if(!Number.isFinite(g.below)||g.below<0||g.below>100)return fail("备用门槛有误");
        Object.assign(pair,{backup_for:parent,backup_below:g.below});backup++;
      }
      return rows.push(pair)-1;
    }
    for(const g of plan.groups)if(g.scenes.length===2){
      const index=add(g,null);
      if(index!==undefined)primary.set(g.key,index);
    }
    for(const g of plan.backups||[])add(g,primary.get(g.primary));
    return {added:rows.slice(existing.length),duplicate,backup,reasons};
  }
  function read(solution,opts){
    if(solution.requireReview&&!solution.review)throw Error("更换相机后请先用「平差后智能选片」重新复核并应用，旧的覆盖估算已解除。");
    const rows=solution.batch;
    if(!rows.length)throw Error("请添加主像对，或从已保存的选片方案导入像对。");
    const needed=used(rows);
    opts.image_ids=opts.image_ids.filter(id=>needed.has(id));
    if(opts.image_ids.length!==needed.size)throw Error("影像已变化，请从同一平差版本重新带入。");
    opts.pairs=rows.map(r=>({...r}));
    if(solution.review)opts.camera_review=solution.review.hash;
  }
  let rendered=null;
  const calibration=$("prod-cal-field");
  const anchor=document.createComment("ShadowCam declaration");
  calibration.before(anchor);
  function edit(solution,invalidate){
    const root=el("batch");
    root.hidden=!solution;
    if(solution===rendered)return;
    rendered=solution;
    anchor.after(calibration);
    root.replaceChildren();
    if(!solution)return;
    const {batch:rows,cameras}=solution;
    const byID=new Map(cameras.map(c=>[c.image_id,c]));
    const choices=node("div",undefined,"pp-fields");
    const left=node("select"),right=node("select"),role=node("select"),threshold=node("input");
    threshold.type="number";threshold.min="0";threshold.max="100";threshold.step="any";threshold.value="0";
    const fields=[["左片",left,"left"],["右片",right,"right"],["用途",role,"role"],["主对覆盖率低于 % 时启用",threshold,"threshold"]];
    for(const [title,input,id] of fields){
      const label=node("label",title);label.append(input);input.id="prod-pair-"+id;choices.append(label);
    }
    const actions=node("div",undefined,"button-row"), notice=node("p","","prod-note"), list=node("div");
    notice.setAttribute("role","status");list.className="pp-list";
    const totals=node("p","","prod-note");totals.id="prod-pair-totals";
    const name=id=>byID.get(id).product_id;
    const add=button("添加像对",()=>{
      const primary=role.value!==""?Number(role.value):null;
      const a=left.value,b=right.value;
      if(!canAdd(a,b))return message("这组影像不能组对或已添加，请重新选择。",true);
      const row={left:a,right:b};
      if(primary!==null){
        if(threshold.value===""||!threshold.validity.valid)return message("请填写 0–100 的启用门槛。填 0 仅在主对失败时启用。",true);
        Object.assign(row,{backup_for:primary,backup_below:Number(threshold.value)});
      }
      rows.push(row);update();message("已添加第 "+rows.length+" 对。可继续添加或检查方案。");
    });
    add.id="prod-pair-add";
    const bring=button("导入已选像对",async()=>{
      const task=current.id;
      bring.disabled=true;message("正在复核选片记录和本地文件…");
      try{
        const plan=await api("tasks/"+task+"/analysis/smart-plan","POST",{});
        if(current?.id!==task||solution!==rendered)return;
        if(!plan.groups?.some(g=>g.scenes.length===2))throw Error("还没有已应用的立体选片方案。请手动添加，或先到在线检索应用方案。");
        const {added,backup,duplicate,reasons}=importGroups(plan,cameras,rows);
        if(added.length){
          if(solution.review&&!confirm("导入会更改当前分组并解除旧的相机复核绑定，已保存的复核版本保留。继续吗？"))return;
          rows.push(...added);update();
        }
        message("新增主对 "+(added.length-backup)+" 对、备用 "+backup+" 对，已在列表 "+duplicate+" 对。"+
          (reasons.length?"另有 "+reasons.length+" 对未导入。"+reasons.slice(0,3).join("。"):"")+
          (solution.requireReview&&!solution.review?" 更换相机后，需先按新版相机复核。":""),!!reasons.length);
      }catch(e){if(solution===rendered)message(e.message,true);}
      finally{bring.disabled=false;}
    });
    bring.id="prod-pair-import";
    function message(text,error=false){
      notice.textContent=text;notice.classList.toggle("error",error);
    }
    const review=button("平差后智能选片",()=>{
      if(dirty||saving||selectionPending)return message("请先保存任务和本地输入选择。",true);
      if(!current?.region)return message("请先在研究区画出要复核的范围并保存。",true);
      window.cameraReview.open(solution,receipt=>{
        if(rendered!==solution||current?.revision!==receipt.revision)throw Error("任务或相机版本已切换，请重新带入。");
        if(receipt.pairs.some(r=>!compatible(byID.get(r.left),byID.get(r.right))))throw Error("已选相机不完整，无法应用这套像对。");
        rows.splice(0,rows.length,...receipt.pairs);
        solution.review=receipt;
        const res=$("prod-res");
        res.value=receipt.spacing;
        res.dispatchEvent(new Event("input",{bubbles:true}));
        update(false);invalidate("已按相机复核更新像对和格距");
        message("已带入 "+rows.length+" 对。请核对下面的分组与匹配参数，再检查方案。");
      });
    });
    review.id="prod-pair-review";review.className="primary";
    const linked=node("div",undefined,"pp-binding");
    linked.id="prod-pair-evidence";
    const detach=button("解除复核绑定",()=>{
      delete solution.review;
      update(false);invalidate("已解除复核绑定，保留当前像对");
      message("现按手动分组处理，已保存的复核记录保留。");
    });
    actions.append(review,bring);
    const manual=node("div",undefined,"button-row");manual.append(add);
    root.append(node("strong","多像对 DEM"),node("p","仅列出同一解算组中可组对的不同观测。共用影像只准备一次。未组对的锚景和桥接景保留在平差解中。","prod-note"),
      actions,linked,calibration,choices,manual,notice,totals,list);
    const exists=(a,b)=>rows.some(r=>pairKey(a,b)===pairKey(r.left,r.right));
    const canAdd=(a,b)=>rows.length<128&&compatible(byID.get(a),byID.get(b))&&!exists(a,b);
    function refreshRight(){
      const before=right.value;
      right.replaceChildren();
      for(const c of cameras){
        if(!compatible(byID.get(left.value),c))continue;
        option(right,c.product_id+(exists(left.value,c.image_id)?" · 已添加":""),c.image_id);
        right.lastElementChild.disabled=!canAdd(left.value,c.image_id);
      }
      if(canAdd(left.value,before))right.value=before;
      else right.value=cameras.find(c=>canAdd(left.value,c.image_id))?.image_id||"";
      add.disabled=!canAdd(left.value,right.value);
    }
    function setRole(){
      threshold.parentElement.hidden=role.value==="";
      message(role.value===""?"主像对依次运行，单对失败会继续其他像对。":"主对失败或 DEM 覆盖不足时运行。填 0 仅在主对失败时启用。");
    }
    let declaredFor="";
    function update(changed=true){
      const shadow=[...used(rows)].filter(id=>byID.get(id)?.sensor==="shadowcam").sort();
      const ids=shadow.join(",");
      if(declaredFor&&ids!==declaredFor)$("prod-cal").checked=false;
      declaredFor=ids;
      calibration.hidden=!shadow.length;
      const unbound=changed&&solution.review;
      if(changed){delete solution.review;invalidate("像对分组已更改");}
      linked.hidden=!solution.review&&!solution.requireReview;
      if(solution.requireReview&&!solution.review)linked.replaceChildren(node("span","旧版复核已解除。请按新版相机重新检查覆盖和交会，再应用推荐。","warning"));
      if(solution.review){
        const r=solution.review;
        linked.replaceChildren(node("span","已绑定复核 "+r.hash.slice(0,8)+" · "+r.spacing+" m · 预计通过 "+r.coverage.toFixed(2)+"%"+(r.satisfied?"":" · 目标未满足")),detach);
      }
      const before=left.value;
      left.replaceChildren();role.replaceChildren();
      option(role,"主像对","");
      for(const a of cameras){
        if(!cameras.some(b=>compatible(a,b)))continue;
        option(left,instrument(a)+" · "+a.product_id,a.image_id);
        left.lastElementChild.disabled=!cameras.some(b=>canAdd(a.image_id,b.image_id));
      }
      const available=Array.from(left.options).filter(o=>!o.disabled);
      left.value=available.find(o=>o.value===before)?.value||available[0]?.value||"";
      refreshRight();setRole();
      if(!available.length)message("已添加所有可用组合或达到 128 对上限。");
      const n=rows.filter(r=>r.backup_for==null).length;
      if(unbound)message("像对有改动，已解除原估算的绑定。可以按当前分组处理或重新智能选片。");
      totals.textContent=`主像对 ${n} · 备用 ${rows.length-n} · 使用 ${used(rows).size} / ${cameras.length} 景`;
      list.replaceChildren();
      rows.forEach((r,i)=>{
        const main=r.backup_for==null;
        if(main)option(role,"备用 · 主对 "+(i+1),i);
        const row=node("div",undefined,"pp-row");
        const remove=button("移除",()=>{
          if(rows.some(v=>v.backup_for===i))return message("请先移除第 "+(i+1)+" 对的备用对，或把备用对转为主对。",true);
          rows.splice(i,1);for(const v of rows)if(v.backup_for>i)v.backup_for--;
          update();
        });
        const flip=button("交换",()=>{[r.left,r.right]=[r.right,r.left];update();});
        const line=node("div");
        line.append(node("strong",`${i+1} · ${name(r.left)} ＋ ${name(r.right)}`),
          node("div",instrument(byID.get(r.left))+" · "+(main?"主对":`备用 · 第 ${r.backup_for+1} 对失败`+(r.backup_below?`或覆盖低于 ${r.backup_below}%`:"")),"prod-note"));
        row.append(line);
        if(!main)row.append(button("转为主对",()=>{delete r.backup_for;delete r.backup_below;update();}));
        for(const b of [flip,remove])b.setAttribute("aria-label",b.textContent+"第 "+(i+1)+" 对");
        row.append(flip,remove);list.append(row);
      });
    }
    left.onchange=()=>{refreshRight();setRole();};
    right.onchange=()=>{add.disabled=!canAdd(left.value,right.value);};
    role.onchange=setRole;update(false);
  }
  const names={succeeded:"已生成",running:"运行中",standby:"未启用",failed:"待重试",pending:"待处理",invalid:"成果失效"};
  function results(run,busy,retry){
    const root=el("state"),rows=run.pair_results||[],done=new Map(run.completed.map(s=>[s.id,s.result]));
    const review=run.selection_evidence,expanded=!!root.querySelector(".pr-actual details[open]");
    const summary=review?[window.cameraReview.evidence(review,expanded)]:[];
    root.hidden=!rows.length&&!review;
    if(!rows.length){root.replaceChildren(...summary);return;}
    const estimates=new Map((review?.pairs||[]).map(i=>[i.id,i]));
    const top=root.querySelector(".pp-list")?.scrollTop||0;
    const list=node("div",undefined,"pp-list");
    const valid=rows.filter(r=>r.status==="succeeded").length;
    root.replaceChildren(...summary,node("strong",`多像对 DEM · 可用 ${valid} / ${rows.length} 对`),
      node("p","各对分别统计研究区内 DEM 有值比例。共景对可能共享误差，覆盖率不能相加。","prod-note"),list);
    for(const p of rows){
      const row=node("div",undefined,"pp-row"),info=node("div");
      const path=p.indices.map(i=>run.snapshot.images[i].product_id).join(" ＋ ");
      const reason=p.primary?`第 ${p.primary} 对失败`+(p.backup_below?`或覆盖低于 ${p.backup_below}%`:""):"";
      const cloud=done.get(p.stereo)?.cloud;
      const forecast=estimates.get(p.id);
      const predicted=forecast?` · 预计通过 ${forecast.expected.toFixed(2)}%`:"";
      const stats=p.status==="succeeded"?` · DEM ${p.coverage?.toFixed(2)??"未知"}%`+
        (Number.isFinite(cloud?.direct_percent)?` · 直接落点 ${cloud.direct_percent.toFixed(2)}%`:""):"";
      info.append(node("strong",`${p.number} · ${path}`),node("div",instrument(p)+(reason?" · 备用条件为"+reason:" · 主对")+
        (p.shared?" · 共享观测":"")+predicted+stats,"prod-note"));
      if(p.message)info.append(node("div",p.message,"error"));
      row.append(info,node("span",names[p.status],p.status==="succeeded"?"pp-ok":"muted"));
      if(!busy&&["failed","invalid"].includes(p.status)){
        const b=button("重试此对",()=>retry("retry-"+p.id,b));b.disabled=run.revision!==run.current_revision;row.append(b);
      }
      if(p.status==="succeeded")row.append(button("查看 DEM",()=>{
        const target=$("prod-result-"+p.dem);
        target?.scrollIntoView({block:"center",behavior:"smooth"});target?.focus({preventScroll:true});
      }));
      list.append(row);
    }
    list.scrollTop=top;
  }
  window.pairBatchUI={edit,read,results,importGroups,automatic,networkLinks};
})();
