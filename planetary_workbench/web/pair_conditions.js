"use strict";
// The manual pair screen and smart selection use the same limits, including explicit zeroes.
window.pairConditions=(()=>{
  const recommended=Object.freeze({min_overlap:20,min_angle:10,max_angle:60,max_ratio:3});
  const fields={
    min_overlap:["重叠率","%",100,"两景重叠的面积占较小足迹的比例"],
    min_angle:["交会角下限","°",180,"两次看向同一地面的视线夹角"],
    max_angle:["交会角上限","°",180,"两次看向同一地面的视线夹角"],
    max_ratio:["分辨率比","",1000,"两景每像素米数之比，越接近 1 越相似"],
    min_coverage:["共同几何覆盖","%",100,"研究区内两景足迹都覆盖的比例"],
    min_effective:["共同有效覆盖","%",100,"研究区内两景均有有效像元的比例。填 0 也会排除未知"],
    max_incidence:["入射角差","°",180,"比较太阳光入射角的差异"],
    max_sun:["太阳方向差","°",180,"比较两次光照方向的夹角"],
    max_days:["观测间隔","天",100000,"两次拍摄相隔的天数"]
  };
  const keys=Object.keys(fields),additional=keys.filter(key=>!(key in recommended));
  function mount(prefix){
    const smart=prefix==="sm",id=name=>prefix+"-"+name;
    const root=$(id("pair-fields")),outer=root.closest("details"),summary=$(id(smart?"pair-summary":"limits-summary"));
    const extra=node("details","","pc-extra"),more=node("summary"),count=node("small");
    const alert=node("div","","pc-error"),buttons=node("div","","pc-actions");
    const common=node("div","","pc-common"),other=node("div","","pc-other"),inputs={};
    alert.id=id("pair-error");alert.setAttribute("role","alert");alert.hidden=true;
    const button=(key,label,title)=>{
      const b=node("button",label);b.type="button";b.id=id(key);b.title=title;buttons.append(b);
    };
    button(smart?"recommend":"defaults","填入推荐值","重叠率至少 20%，交会角 10° 至 60°，分辨率比至多 3。保留更多条件。");
    button(smart?"clear-pairs":"clear-limits","清空全部","清空全部像对数值条件，包括更多条件");
    buttons.append(node("small","留空不限","muted"));
    for(const key of keys){
      const [label,unit,max,hint]=fields[key],input=node("input");
      input.type="number";input.id=id(key);input.min=key==="max_ratio"?"1":"0";
      input.max=max;input.step="any";input.placeholder="不限";input.title=hint;
      input.setAttribute("aria-label",label+(key.includes("angle")?"":key.startsWith("min")?"下限":"上限")+(unit?"（"+unit+"）":""));
      if(!smart)input.name=key;
      inputs[key]=input;
    }
    function single(key){
      const [name,unit,,hint]=fields[key];
      const bound=key.startsWith("min")?"下限":"上限";
      const label=node("label",name+bound+(unit?" "+unit:""));
      label.title=hint;label.append(inputs[key]);
      return label;
    }
    const range=node("div","","pc-angle"),row=node("div");
    row.append(inputs.min_angle,node("span","至"),inputs.max_angle);
    range.append(node("label","交会角范围（°）"),row);
    range.firstChild.htmlFor=inputs.min_angle.id;
    common.append(single("min_overlap"),range,single("max_ratio"));
    for(const key of additional)other.append(single(key));
    more.append("更多条件 ",count);
    extra.append(more,other,node("small","设置条件后，缺少相应数据的像对可能被排除。共同有效填 0 也会排除未知。","muted"));
    root.replaceChildren(buttons,common,alert,extra);
    const filled=k=>inputs[k].value!=="";
    const describe=k=>fields[k][0]+(k.startsWith("min")?" ≥":" ≤")+inputs[k].value+fields[k][1];
    function refresh(){
      const {min_angle:lo,max_angle:hi}=inputs;
      const reversed=lo.valueAsNumber>hi.valueAsNumber;
      lo.setCustomValidity(reversed?"交会角下限不能大于上限。":"");
      const status=smart?"all":$("an-effective-status").value;
      const conflict=status==="unknown"&&filled("min_effective")?
        "要查未知像对，请留空共同有效下限。填 0 也会排除未知。":
        status==="zero"&&inputs.min_effective.valueAsNumber>0?
        "只查交集为 0% 的像对时，共同有效下限应留空或填 0。":"";
      inputs.min_effective.setCustomValidity(conflict);
      const bad=keys.find(key=>!inputs[key].validity.valid);
      for(const key of keys){
        const input=inputs[key];
        if(!input.validity.valid){input.setAttribute("aria-invalid","true");input.setAttribute("aria-describedby",alert.id);}
        else{input.removeAttribute("aria-invalid");input.removeAttribute("aria-describedby");}
      }
      let error="";
      if(bad){
        const input=inputs[bad];
        error=input.validity.customError?input.validationMessage:fields[bad][0]+"应在 "+input.min+" 到 "+input.max+" 之间，可留空。";
      }
      if(alert.textContent!==error)alert.textContent=error;
      alert.hidden=!error;
      const active=keys.filter(filled),extras=additional.filter(filled);
      const standard=Object.keys(recommended).every(k=>inputs[k].valueAsNumber===recommended[k]);
      const brief=[];
      if(filled("min_overlap"))brief.push(describe("min_overlap"));
      if(filled("min_angle")&&filled("max_angle"))brief.push("交会角 "+lo.value+"–"+hi.value+"°");
      else if(filled("min_angle")||filled("max_angle"))brief.push("交会角 "+(filled("min_angle")?"≥"+lo.value:"≤"+hi.value)+"°");
      if(filled("max_ratio"))brief.push(describe("max_ratio"));
      count.textContent=extras.length?"已设 "+extras.length+" 项":"覆盖、光照与时间";
      count.title=extras.map(describe).join(" · ");
      if(extras.length)brief.push(extras.length===1?describe(extras[0]):(brief.length?"另设 ":"已设 ")+extras.length+" 项");
      summary.textContent=bad?"请检查"+fields[bad][0]:!active.length?"不限":smart?
        (standard?"推荐值"+(extras.length?" + "+extras.length+" 项":""):"自定 "+active.length+" 项"):brief.join(" · ");
      summary.title=active.map(describe).join(" · ")||"未设置数值门槛，仍须满足基本配对条件";
      summary.classList.toggle("pc-invalid",!!bad);
      return bad;
    }
    function write(values,partial=false){
      for(const key of keys)if(!partial||key in values)inputs[key].value=values[key]??"";
      refresh();
    }
    root.addEventListener("input",refresh);
    root.addEventListener("invalid",event=>{
      outer.open=true;
      if(extra.contains(event.target))extra.open=true;
      refresh();
    },true);
    // On narrow sidebars, keep the newly opened controls in view.
    if(smart)for(const section of [outer,extra])section.addEventListener("toggle",()=>{
      if(section.open&&outer.open&&section.getClientRects().length)
        section.scrollIntoView({block:"nearest"});
    });
    function focus(key){
      outer.open=true;
      if(additional.includes(key))extra.open=true;
      const field=inputs[key]||outer.querySelector("summary");
      field.focus();field.scrollIntoView({block:"nearest"});
    }
    return {refresh,write,focus,fields:Object.values(inputs),resetView(){outer.open=extra.open=false;}};
  }
  function explain({key,value},filters){
    if(key==="same_observation")return "两景属于同次观测或拍摄时间相同，请补选另一次观测。";
    if(key==="different_sensors")return "两景来自不同仪器，请选同一仪器的两次观测。";
    if(key==="no_common_area")return "两景在当前分析范围内没有共同面积，请先核对足迹。";
    if(key==="effective_status")return "共同有效覆盖"+(value==null?"未知":"约 "+value.toFixed(2)+"%")+"，与所选状态不符。";
    const [label,unit]=fields[key],name=key.includes("angle")?"交会角":label;
    const limit=(key.startsWith("min")?"下限 ":"上限 ")+filters[key]+unit;
    if(value==null)return name+"未知，无法核对"+limit+"。"+(key==="min_effective"?"请先分析有效区。":"可核对元数据或将此项留空。");
    const rounded=Number(value.toFixed(2));
    return name+"约 "+(rounded===filters[key]?value:rounded)+unit+"，未通过当前"+limit+"。";
  }
  function describeExclusion({key,count,missing},limits,status){
    const total=count+" 对";
    if(key==="no_common_area")return total+"在分析范围内没有共同面积";
    if(key==="different_sensors")return total+"来自不同仪器";
    if(key==="same_observation")return total+"属于同次观测或拍摄时间相同";
    const unknown=missing?"（其中 "+missing+" 对数据未知）":"";
    if(key==="effective_status")return total+"不符合共同有效状态「"+status+"」"+unknown;
    const [label,unit]=fields[key];
    const name=key.includes("angle")?"交会角":label;
    const below=key.startsWith("min");
    const value=limits[key]+unit;
    if(missing===count)return total+"缺少"+name+"数据，无法核对"+(below?"下限 ":"上限 ")+value;
    if(missing)return total+"未通过"+name+(below?"下限 ":"上限 ")+value+unknown;
    return total+"的"+name+(below?"低于 ":"超过 ")+value;
  }
  function guide(){
    const dialog=$("pair-guide");
    dialog.querySelector("details").open=false;
    dialog.showModal();dialog.scrollTop=0;
  }
  for(const b of document.querySelectorAll("[data-pair-guide]"))b.onclick=guide;
  return {recommended,keys,mount,guide,explain,describeExclusion};
})();
