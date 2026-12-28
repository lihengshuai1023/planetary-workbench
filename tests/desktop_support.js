(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const c=k=>$("cn-"+k),j=k=>$("jnt-"+k),v=k=>$("jsup-"+k);
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  function check(ok,label){if(!ok)throw Error([label,c("message").textContent,j("hint").textContent,v("message")?.textContent,v("status")?.textContent].join(" | "));}
  async function until(fn,text,n=300){
    for(let i=0;i<n;i++){if(fn())return;await sleep(100);}
    check(false,text);
  }
  const change=(field,value)=>{field.value=value;field.dispatchEvent(new Event("change"));};
  const rows=()=>v("results").querySelectorAll("tbody tr"),first=()=>rows()[0].querySelector("button");
  async function loaded(){
    await until(()=>!v("pane").hidden||v("message").classList.contains("error"),"量测分布未载入");
    check(!v("pane").hidden&&v("dialog").open&&v("map").querySelector(".ol-viewport"),"地图未显示");
    check(v("dialog").scrollWidth<=v("dialog").clientWidth+2&&v("report").scrollWidth<=v("report").clientWidth+2,"面板越界");
  }
  async function capture(name){
    await sleep(450);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截图失败");}
  }
  try{
    await openTask(f.task);
    window.controlUI.showVersion({run_id:f.run,version:f.version});
    await until(()=>!c("review").hidden&&!c("bundle").disabled&&c("summary").textContent.includes("终检"),"没有打开量测版本",950);
    c("bundle").click();
    await until(()=>j("dialog").open&&j("history").options.length,"相机版本");
    if(j("history").value!==f.solution)change(j("history"),f.solution);
    await until(()=>j("connectivity")&&(f.connectivity||j("support")&&j("purpose")),"量测检查入口未打开");
    // 有调参组时默认保留调参样本。这个测试明确查看终检组。
    if(!f.connectivity){
      change(j("purpose"),"check");
      check(j("purpose").value==="check","测试样本缺少终检组");
    }
    const orig=id=>$("cns-"+id);
    const g=id=>$("cng-"+id),graphReady=()=>g("dialog").open&&!g("body").hidden&&g("nodes").children.length===f.nscenes;
    function checkGraph(){
      check(g("dialog").scrollWidth<=g("dialog").clientWidth+1&&g("inspector").scrollWidth<=g("inspector").clientWidth+1,"连接图面板越界");
      const bounds=g("map").getBoundingClientRect(),seen=[];
      for(const b of g("nodes").children){
        const rect=b.getBoundingClientRect();
        check(rect.left>=bounds.left&&rect.right<=bounds.right&&rect.top>=bounds.top&&rect.bottom<=bounds.bottom,"景号超出范围 "+b.textContent);
        for(const other of seen){
          const dx=rect.left+rect.width/2-other.left-other.width/2,dy=rect.top+rect.height/2-other.top-other.height/2;
          check(Math.hypot(dx,dy)>=(rect.width+other.width)/2-1,"景号互相压盖 "+b.textContent);
        }
        seen.push(rect);
      }
    }
    j("connectivity").click();
    await until(graphReady,"未打开平差前后连接图");
    check(!g("stage").hidden&&g("stage").value==="adjusted"&&g("version").textContent.includes(f.solution.slice(0,8)),"未读取当前相机解");
    checkGraph();
    await capture("connectivity-joint");
    g("spread").click();
    check(g("figure").hidden&&g("rows").children.length===f.nscenes&&!g("fit-note").hidden,"未显示全部影像原图支撑");
    const sort=id=>g("columns").querySelector('[data-sort="'+id+'"]');
    function numbers(col){return Array.from(g("rows").children,x=>parseFloat(x.cells[col].textContent));}
    sort("rmse").click();
    check(numbers(6).every((v,i,a)=>!i||v<=a[i-1]||!Number.isFinite(v)),"拟合残差没有按大小排列");
    sort("rmse").click();
    check(g("columns").querySelector("[aria-sort]").getAttribute("aria-sort")==="ascending","未切换升序");
    g("rows").firstChild.querySelector("button").click();
    check(g("focus").textContent.includes("本景保留"),"未同步原图统计");
    await capture("connectivity-spread");
    change(g("stage"),"original");
    check(!sort("rmse")&&g("fit-note").hidden&&!g("focus").textContent.includes("本景保留"),"原始网保留平差统计");
    change(g("stage"),"adjusted");
    for(const [kind,axis] of [["line_gap","行"],["column_gap","列"]]){
      const target=g("rows").querySelector('button[data-gap="'+kind+'"]');
      check(target,"缺少空段按钮");
      target.click();
      await until(()=>orig("dialog").open&&!orig("body").hidden,"未定位原图 "+orig("message").textContent);
      const range=target.title.split(" · 原图"+axis+" ")[1].split("（")[0];
      check(orig("location").textContent.includes("原图"+axis+" "+range+"（从 0 起算）")&&
         orig("image").value===target.closest("tr").dataset.index&&!orig("all").hidden,"原图与表格空段不一致");
      check(orig("version").textContent.includes(f.solution.slice(0,8)),"空段未按平差后查看");
      orig("all").click();
      await until(()=>!orig("body").hidden&&!orig("location").textContent.includes("橙色空段"),"解除定位后空段残留");
      orig("close").click();
    }
    g("rows").firstChild.lastChild.firstChild.click();
    await until(()=>orig("dialog").open&&!orig("body").hidden,"支撑汇总无法打开原图");
    check(orig("peer").value===""&&orig("version").textContent.includes(f.solution.slice(0,8)),"未打开同版本整景量测");
    orig("close").click();
    g("clear").click();g("spread").click();
    change(g("filter"),"fit");
    check(!g("limit").hidden&&g("list").querySelector(".cng-measure")&&g("list").textContent.includes("P90"),"未定位拟合残差");
    g("px").value="9999999";g("px").dispatchEvent(new Event("input"));
    check(g("count").textContent.includes("0 条")&&!g("list").querySelector(".cng-row"),"最大残差阈值未生效");
    g("px").value="";g("px").dispatchEvent(new Event("input"));
    await capture("connectivity-residuals");
    change(g("filter"),"all");
    if(f.nscenes===35){
      check(g("summary").textContent.includes("117 → 117")&&g("summary").textContent.includes("无绕行路径2 → 2"),"35 景的连接统计不一致");
      g("next").click();
      check(g("page").textContent==="2 / 3","连接列表分页失效");
      change(g("filter"),"cross");
      check(g("count").textContent==="38 条连接"&&g("nav").hidden,"跨源范围未更新");
      await capture("connectivity-cross");
    }
    change(g("filter"),"weak");
    change(g("stage"),"original");
    check(!g("summary").textContent.includes("→")&&g("anchor").hidden,"原始网残留平差统计");
    change(g("filter"),"all");
    g("list").querySelector(".cng-row .cn-row button:last-child").click();
    await until(()=>orig("dialog").open&&!orig("body").hidden,"原始网无法回到量测");
    check(orig("peer").value!==""&&!orig("version").textContent.includes(f.solution.slice(0,8))&&!orig("info").textContent.includes("拟合 → 有支撑"),"原网逐点复核仍按平差后统计");
    orig("close").click();
    change(g("stage"),"adjusted");
    const pick=g("nodes").querySelector("button.cng-cut")||g("nodes").firstChild;
    pick.click();
    check(pick.getAttribute("aria-pressed")==="true"&&g("scene").value===pick.dataset.index,"没有定位到影像");
    await capture("connectivity-selected");
    g("clear").click();
    g("list").querySelector(".cng-row .cn-row button:last-child").click();
    await until(()=>orig("dialog").open&&!orig("body").hidden,"连接图打开像对原图支撑");
    check(orig("version").textContent.includes(f.solution.slice(0,8)),"平差后逐点复核未带入相机版本");
    check(orig("peer").value!==""&&orig("list").querySelector(".cns-row"),"没有载入两端的量测");
    orig("close").click();
    check(graphReady(),"原像对比关闭后未回到控制网连接图");
    if(f.connectivity){
      change(g("filter"),"fit");
      const locate=g("list").querySelector(".cng-measure"), code=locate.title.split(" ")[1].split("，")[0];
      locate.click();
      await until(()=>$("cme-dialog").open&&$("cme-code").textContent===code,"未载入最大残差对应的原图量测");
      $("cme-close").click();
      state.ok=true;return;
    }
    g("close").click();
    check(j("dialog").open&&!g("dialog").open,"退出连接图时未返回相机解");
    j("original").click();
    const originalReady=()=>orig("dialog").open&&!orig("body").hidden;
    await until(originalReady,"平差后原图对比没有打开");
    check(orig("version").textContent.includes(f.solution.slice(0,8))&&orig("info").textContent.includes("拟合 → 有支撑"),"原图分布与平差版本不符");
    check(orig("inspector").scrollWidth<=orig("inspector").clientWidth+1,"原图支撑列表横向溢出");
    await capture("support-original");
    orig("zoom").click();
    const peer=[...orig("peer").options].find(o=>o.value&&!o.textContent.includes("· 0 点"));
    check(peer,"控制网没有直接连接");
    change(orig("peer"),peer.value);
    await until(originalReady,"原图分布切换连接");
    check(orig("zoom").getAttribute("aria-pressed")==="true"&&orig("list").querySelector(".cns-row"),"连接支撑为空");
    await capture("support-linked");
    change(orig("image"),peer.value);await until(originalReady,"换到对端原图");
    check(orig("zoom").getAttribute("aria-pressed")==="false"&&orig("peer").value==="","上一景范围或对端残留");
    orig("close").click();
    check(j("dialog").open&&j("history").value===f.solution,"关闭对比时未返回原来的相机解");
    change(j("zone"),f.group);
    j("support").click();
    await loaded();
    check(v("status").textContent.includes(f.adjusted.toString())&&v("status").textContent.includes("采用 "+f.n+" / "),"版本或样本范围错误");
    if(f.compare){
      check(v("region").disabled&&v("area").options.length===2,"没有区分原来和当前研究区");
      await capture("support-unbounded");
      change(v("area"),"current");
      await loaded();
    }
    if(f.nscenes===35)check(v("status").textContent.includes("区外 224")&&v("status").textContent.includes("不能用外围"),"错误外推外围结果");
    await capture("support-edges");
    if(!v("region").disabled){
      v("region").click();v("markers").click();
      change(v("divisions"),"8");change(v("divisions"),"32");
      await loaded();
      check(v("status").textContent.includes("格宽")&&!v("markers").checked,"重算或图层设置异常");
      v("markers").click();v("region").click();
      await capture("support-core");
    }
    first().click();
    await loaded();
    check(v("mode").value==="point"&&v("scene").value==="pair"&&!v("back").hidden,"像对没有展开");
    const track=first().textContent;
    first().click();
    check(v("picked").textContent.includes(track)&&v("picked").textContent.includes("ΔX"),"量测未定位");
    await capture("support-endpoints");
    v("back").click();await loaded();
    check(!v("picked").textContent.includes("ΔX"),"仍有上一组量测");
    change(v("mode"),"camera");
    check(rows().length===f.nscenes,"缺少无量测的影像");
    v("results").querySelector("th:nth-child(4) button").click();
    check(v("results").querySelector("th:nth-child(4)").getAttribute("aria-sort")==="descending","排序异常");
    await capture("support-scenes");
    first().click();await loaded();
    check(v("scene").value!==""&&v("mode").value==="edge","逐景过滤");
    change(v("scope"),"all");
    v("close").click();
    await sleep(500);
    check(!v("dialog").open&&j("dialog").open&&!v("map").childElementCount,"关闭时仍有地图或关闭了其他窗口");
    j("support").click();
    await loaded();
    check(v("scope").value==="common"&&v("scene").value==="","没有恢复原来的统计口径");
    if(f.separate&&f.nscenes===35){
      v("close").click();
      change(j("history"),f.separate);
      await until(()=>j("connectivity"),"分网结果未打开");
      j("connectivity").click();
      await until(graphReady,"未载入分网连接图");
      check(g("version").textContent.includes(f.separate.slice(0,8))&&g("summary").textContent.includes("117 → 79")&&g("summary").textContent.includes("连通组1 → 7"),"分网后保留连接不符");
      checkGraph();
      check(g("focus").textContent.includes("孤立景"),"没有提示分网后的孤立影像");
      await capture("connectivity-sensor");
      change(g("filter"),"lost");
      check(g("count").textContent==="38 条未采用连接","分网遗漏的跨源连接数不符");
      await capture("connectivity-lost");
      change(g("stage"),"original");
      check(g("filter").value==="all"&&g("gone").hidden,"原始网仍显示未采用范围");
      g("close").click();
    }
    j("close").click();
    await until(()=>!v("dialog").open,"退出版本后地图未关闭");
    state.ok=true;
  }catch(e){state.error=e.message+" "+e.stack;}
  finally{state.done=true;}
})();void 0;
