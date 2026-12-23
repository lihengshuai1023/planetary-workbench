(async()=>{
  const test=window.archiveTest={},f=window.archiveFixture;
  const el=k=>$("cpr-"+k),c=k=>$("cn-"+k),pause=t=>new Promise(r=>setTimeout(r,t));
  function check(value,msg){if(!value)throw Error(msg+" | "+el("note").textContent+" | "+c("message").textContent);}
  async function wait(fn,label,n=450){
    test.stage=label;
    for(let i=0;i<n;i++){if(fn())return;await pause(100);}
    check(false,label);
  }
  const choose=(e,v)=>{e.value=v;e.dispatchEvent(new Event("change"));};
  async function shot(key){
    await pause(300);
    if(f.snapshots){test.capture=key;await wait(()=>!test.capture,"截图 "+key);}
  }
  try{
    await openTask(f.task);window.controlUI.showVersion({run_id:f.run,version:f.version});
    await wait(()=>!c("review").hidden&&!c("replay").disabled&&!c("replay").hidden,"打开量测版本");
    c("replay").click();
    await wait(()=>el("dialog").open&&el("history").value&&!el("export").disabled,"查看复核记录");
    if(el("history").value!==f.expected)choose(el("history"),f.expected);
    await wait(()=>el("results").textContent.includes(f.camera.slice(0,8))&&!el("export").disabled,"检查版本");
    const line=el("results").querySelector("tbody tr").cells;
    check(Number(line[1].innerText.split("/")[0].replaceAll(",",""))===f.n,"共同样本数");
    check(Math.abs(Number(line[5].innerText)-f.rms)<.00051,"相机误差");
    choose(el("source"),f.camera);
    check(!el("check").disabled&&el("start").disabled,"核对前不得启动");
    el("check").click();
    await wait(()=>!el("start").disabled,"应能核对两网");
    check(el("preview").textContent.includes(f.sameVersion?"原版自检":"跨网复核"),"网间关系");
    check(el("scroll").scrollWidth<=el("scroll").clientWidth+1,"复核弹窗超宽");
    await shot("check-two-networks");
    function selectFine(){
      el("fine").open=true;
      choose(el("finer"),f.fine.run);
      for(const key of ["radius_m","secondary_m","search_m"]){
        el(key).value=f.fine[key];el(key).dispatchEvent(new Event("input"));
      }
    }
    if(f.fine){
      check(el("finer").value===""&&el("radii").hidden,"不得默认开启重测");
      selectFine();check(el("start").disabled&&!el("radii").hidden,"开启重测需要重新核对");
      el("secondary_m").value=el("radius_m").value;
      el("check").click();
      await wait(()=>!el("check").disabled&&el("preview").classList.contains("error"),"窗口尺寸须递增");
      check(el("start").disabled&&el("preview").textContent.includes("第二个"),"参数问题缺少修正提示");
      selectFine();el("check").click();
      await wait(()=>!el("start").disabled,"核对同版更细正射");
      check(el("preview").innerText.includes(f.fine.count+" 对原始位置"),"重测范围有误");
      await shot("fine-options");
    }
    if(f.live){
      el("start").click();
      await wait(()=>!el("stop").hidden&&!el("stop").disabled,"后台已启动");
      const stopped=el("history").value;
      check(stopped!==f.expected,"工作没有独立编号");
      el("close").click();await wait(()=>!el("dialog").open,"关闭运行弹窗");
      c("replay").click();await wait(()=>el("dialog").open&&el("history").value===stopped&&!el("stop").hidden&&!el("stop").disabled,"恢复监看");
      if(f.fine){
        check(el("finer").value===f.fine.run&&el("finer").disabled&&!el("radii").hidden&&
          ["radius_m","secondary_m","search_m"].every(k=>el(k).disabled&&el(k).valueAsNumber===f.fine[k])&&
          el("preview").innerText.includes("重测调参点"),"重开时正在使用的重测参数不一致");
      }
      el("stop").click();
      await wait(()=>el("stop").hidden&&el("note").textContent.includes("已停止"),"复核停止");
      check(el("export").disabled&&!el("results").children.length,"停止后不可沿用上一份结果");
      choose(el("source"),f.camera);if(f.fine)selectFine();el("check").click();
      await wait(()=>!el("start").disabled,"重试前核对");
      el("start").click();
      await wait(()=>!el("stop").hidden&&!el("stop").disabled,"重新启动");
      const done=el("history").value;
      check(![stopped,f.expected].includes(done),"重试必须另存记录");
      await wait(()=>el("history").selectedOptions[0]?.textContent.includes("正在复核")&&el("progress").value>0&&
          el("preview").textContent.includes(f.camera.slice(0,8)),"复核阶段和所选相机保持同步");
      await shot("check-reading");
      await wait(()=>el("stop").hidden&&!el("export").disabled,"完成复核与导出",1900);
      check(el("history").value===done&&el("results").textContent.includes(f.camera.slice(0,8)),"复核混入其他结果");
      const final=el("results").querySelector("tbody tr").cells;
      check(Math.abs(Number(final[5].innerText)-f.rms)<.00051,"重试结果改变");
      check(!!el("support")&&!!el("envelope"),"应可按量测对和原像支撑定位");
    }
    if(f.fine){
      const g=f.fine,panel=el("fine-result"),list=el("fine-list");
      check(panel?.textContent.includes(g.paired+" / "+g.total+" 对可比"),"重测同点总数");
      check(el("history").selectedOptions[0].textContent.includes("米重测"),"缺少重测标记");
      panel.scrollIntoView({block:"start"});await shot("fine-summary");
      const rows=()=>list.querySelectorAll("tbody tr"), count=n=>list.textContent.includes("共 "+n+" 对");
      list.open=true;
      await wait(()=>rows().length&&count(g.total),"查看重测明细");
      list.scrollIntoView({block:"start"});await shot("fine-table");
      check(el("scroll").scrollWidth<=el("scroll").clientWidth+1&&list.scrollWidth<=list.clientWidth+1,"明细超宽");
      if(g.positions||f.live){
        const map=k=>$("jsup-"+k),marker=()=>map("results").querySelector("tbody button");
        check(el("fine-map").innerText.includes(g.paired+" 对")&&!el("fine-map").disabled,"地图应覆盖全部筛选页");
        choose(el("fine-direction"),"reverse");el("fine-map").click();
        const plotted=key=>map("dialog").open&&!map("pane").hidden&&
          map("status").textContent.includes(key+" 版位置")&&marker();
        await wait(()=>plotted("B")||map("message").classList.contains("error"),"按重测位置查看全部量测");
        check(plotted("B")&&map("status").textContent.includes("共同 "+g.paired+" 对")&&
          map("status").textContent.includes("右定左测"),"位置和统计 "+map("message").innerText);
        choose(map("mode"),"point");marker().click();
        await wait(()=>map("original"),"选中重测地物");
        const currentPoint=()=>map("results").querySelector("[data-marker][aria-current]");
        const activeLabel=currentPoint()?.getAttribute("aria-label");
        check(activeLabel&&map("picked").innerText.includes("①")&&map("picked").innerText.includes("②"),
          "表格与两端缺少对应标识");
        await shot("fine-map");
        map("endpoints").click();
        await wait(()=>map("scale").innerText.includes("仅放大量测图形"),"单独放大量测端点");
        await shot("fine-endpoints");
        for(const key of ["B","A"]){
          if(key==="A"){
            choose(map("location"),key);await wait(()=>plotted(key),"按原量测位置复核");
            check(currentPoint()?.getAttribute("aria-label")===activeLabel&&map("picked").innerText.includes("A 版位置"),
              "切换版本后未保留同一地物和像对");
          }
          map("original").click();
          await wait(()=>$("jobs-frames").querySelectorAll("canvas").length===2,"从地图到影像 "+key);
          check($("jobs-variant").value===(key==="B"?"reverse":"original"),"地图定位端与原图切换错误");
          $("jobs-close").click();
          await wait(()=>!$("jobs-pair-dialog").open,"从影像返回对照地图");
        }
        map("near").click();
        await wait(()=>plotted("A")&&map("fine-support")&&!map("near-csv").disabled,"展开已筛选地物的原图支撑");
        const detail=map("fine-support").innerText;
        check(map("status").innerText.includes("按 A 原量测固定")&&map("picked").innerText.includes("B 两端原像位移"),
          "局部比较缺少 A/B 参照说明");
        choose(map("location"),"B");
        await wait(()=>plotted("B")&&map("fine-support")&&!map("near-csv").disabled,"切换本组的另一端定位");
        check(map("fine-support").innerText===detail&&currentPoint()?.getAttribute("aria-label")===activeLabel,
          "切换定位版本不应更换邻域及选中地物");
        await shot("fine-nearby");
        const oldClick=HTMLAnchorElement.prototype.click,oldCreate=URL.createObjectURL,stored=new Map();
        let csv,filename;
        try{
          URL.createObjectURL=function(blob){const url=oldCreate.call(URL,blob);stored.set(url,blob);return url;};
          HTMLAnchorElement.prototype.click=function(){filename=this.download;csv=stored.get(this.href);};
          map("near-csv").click();
          await wait(()=>csv||!map("near-csv").disabled,"导出重测支撑");
          check(csv&&filename.endsWith("-reverse.csv"),"局部重测导出 "+map("near-hint").innerText);
          const records=(await csv.text()).trim().split(/\r?\n/);
          check(records.length===g.paired+1&&records[0].includes("B_distance_to_A_fit_center_m")&&
            records.slice(1).every(v=>v.includes(",original,reverse,B,")&&v.includes("not_evaluated")),
            "局部重测导出应为全部筛选页的共同样本");
          test.fineLocal=records.length-1;
        }finally{HTMLAnchorElement.prototype.click=oldClick;URL.createObjectURL=oldCreate;}
        map("close").click();await wait(()=>!map("dialog").open,"从重测地图返回明细");
        choose(el("fine-direction"),"forward");
      }
      if(g.total>20){
        const first=rows()[0].innerText;
        el("fine-next").click();
        await wait(()=>rows().length&&list.textContent.includes("第 2 /"),"翻页显示下一批");
        check(first!==rows()[0].innerText,"翻页内容相同");
      }
      choose(el("fine-group"),"cross");
      await wait(()=>rows().length,"跨传感器筛选");
      check([...rows()].every(r=>r.cells[0].innerText.includes("RC")&&r.cells[0].innerText.includes("SE")),"筛选混入同源影像");
      choose(el("fine-group"),"all");choose(el("fine-change"),"worse");
      await wait(()=>rows().length&&rows()[0].innerText.includes("双向增大"),"按误差变化筛选");
      const code=rows()[0].querySelector("button").textContent;
      el("fine-search").value=code;
      el("fine-search").dispatchEvent(new KeyboardEvent("keydown",{key:"Enter"}));
      await wait(()=>rows().length===1&&count(1),"全表定位地物");
      rows()[0].querySelector("button").click();
      const obs=k=>$("jobs-"+k),frames=()=>obs("frames").querySelectorAll("canvas");
      async function loaded(stage){
        await wait(()=>frames().length===2||obs("hint").classList.contains("error"),stage);
        check(frames().length===2,stage+" "+obs("hint").innerText);
        check(obs("content").scrollWidth<=obs("content").clientWidth+1,stage+" 超宽");
      }
      await loaded("左定右测");
      check(obs("variant").value==="forward"&&obs("space").value==="ground"&&
        obs("scale").textContent.includes(g.res+" 米/像素")&&obs("track").textContent.includes(code),"重测位置错版");
      const xy=()=>Array.from(obs("frames").querySelectorAll("section"),e=>e.children[1].innerText);
      const forward=xy();
      await shot("fine-forward");
      choose(obs("variant"),"reverse");await loaded("右定左测");
      const reverse=xy();
      choose(obs("variant"),"same");await loaded("原位置反投");
      const same=xy();
      check(same[0]===forward[0]&&same[1]===reverse[1]&&same[0]!==reverse[0]&&same[1]!==forward[1],"方向或独立坐标不符");
      choose(obs("variant"),"original");await loaded("原量测");
      check(obs("scale").textContent.includes("构网时")&&!obs("scale").textContent.includes(g.run.slice(0,8)),"原正射指向错误");
      choose(obs("variant"),"reverse");await loaded("切回重测");
      choose(obs("space"),"native");await loaded("回到原像");await shot("fine-native");
      choose(obs("space"),"centered");await loaded("各自居中");
      check(obs("blend").hidden&&obs("note").innerText.includes("各自量测居中"),"窗口范围解释");
      obs("close").click();await wait(()=>!obs("pair-dialog").open,"关闭重测查看");
      check(rows().length===1&&el("fine-search").value===code,"返回后丢失地物");
      el("fine-reuse").click();
      check(el("finer").value===g.run&&el("radius_m").valueAsNumber===g.radius_m&&el("start").disabled,"沿用参数需重新核对");
      if(f.live){
        choose(el("history"),f.expected);
        await wait(()=>!el("export").disabled&&el("fine-result"),"原重测版仍有效");
      }
      test.fine=code;
    }
    if(!f.fine&&el("support")){
      choose(el("group"),"cross");
      el("support").click();
      const map=k=>$("jsup-"+k);
      await wait(()=>map("dialog").open&&!map("pane").hidden&&map("map").querySelector(".ol-viewport"),"地图未载入");
      check(map("purpose").textContent.includes("跨传感器"),"分组未传至地图");
      const first=()=>map("results").querySelector("tbody button");
      await wait(first,"缺少跨源量测");
      choose(map("mode"),"cell");
      check(first()?.dataset.cell,"缺少量测网格");
      await shot("check-grid");
      if(f.live===false&&f.gridClick){
        const viewport=map("map").querySelector(".ol-viewport"),box=viewport.getBoundingClientRect();
        for(const kind of ["pointerdown","pointerup"]){
          viewport.dispatchEvent(new PointerEvent(kind,{pointerId:8,isPrimary:true,button:0,pointerType:"mouse",
            clientX:box.left+box.width*.55,clientY:box.top+box.height*.46,bubbles:true}));
        }
        await wait(()=>!map("pane").hidden&&map("cell-back"),"直接点击地图选择网格",95);
        map("cell-back").click();
        await wait(()=>!map("pane").hidden&&first()?.dataset.cell,"地图返回格网列表");
      }
      first().click();
      await wait(()=>map("cell-back")&&!map("pane").hidden&&first(),"按研究区网格核对");
      check(map("status").textContent.includes("地物")&&map("mode").value==="point","本格对应点与地物统计");
      first().click();
      await wait(()=>map("original"),"网格核对量测");
      await shot("check-cell");
      map("cell-back").click();
      await wait(()=>!map("pane").hidden&&first()?.dataset.cell,"返回网格列表");
      const empty=map("results").querySelector("button[title=无同格样本]");
      if(empty){
        empty.click();
        await wait(()=>map("cell-back")&&!map("pane").hidden,"无同格样本");
        check(!first()&&map("status").textContent.includes("无法评估"),"无同格样本不应显示零误差");
        await shot("check-empty");
        map("cell-back").click();
        await wait(()=>!map("pane").hidden&&first()?.dataset.cell,"空格返回网格");
      }
      choose(map("mode"),"edge");
      first().click();
      await wait(()=>!map("pane").hidden&&map("mode").value==="point"&&first(),"像对定位");
      first().click();
      await wait(()=>map("picked").textContent.includes("定位两端"),"需要两端独立位置");
      await shot("check-map");
      map("original").click();
      const obs=k=>$("jobs-"+k),panes=()=>obs("frames").querySelectorAll("canvas");
      await wait(()=>panes().length===2||obs("hint").classList.contains("error"),"查看原像");
      check(panes().length===2,"原片加载 "+obs("hint").innerText);
      check(obs("frames").innerText.includes("列")&&obs("frames").innerText.includes("最近像元原值"),"像点坐标");
      check(obs("track").innerText.includes(f.version.slice(0,8)),"量测版本错位");
      check(["NAC","I/F","ShadowCam","辐亮度"].every(k=>obs("frames").innerText.includes(k)),"量纲未标明");
      if(el("envelope"))check(obs("frames").textContent.includes("拟合行"),"未标原图行支撑");
      check(obs("content").scrollWidth<=obs("content").clientWidth+2,"原像窗口溢出");
      const image=c=>c.getContext("2d").getImageData(440,440,145,145).data;
      const rgb=Array.from(panes(),image);
      await shot("check-original");
      obs("mark").click();
      check([...panes()].every((c,i)=>image(c).some((v,j)=>v!==rgb[i][j])),"十字标志未切换");
      const saved=panes()[0];choose(obs("size"),"257");choose(obs("size"),"65");
      await wait(()=>panes().length===2&&panes()[0]!==saved,"切换窗口");
      check(obs("size").value==="65"&&!obs("mark").checked,"窗口切换状态");
      obs("close").click();
      await wait(()=>!obs("pair-dialog").open&&map("dialog").open&&map("picked").innerText.includes("核对原像"),"返回地图");
      check(!map("near").hidden&&map("local").hidden,"应按需打开局部支撑");
      map("back").click();
      await wait(()=>!map("pane").hidden&&map("back").hidden,"返回全组");
      map("near").click();
      await wait(()=>!map("pane").hidden&&map("near-hint").textContent.includes("1024"),"按两景原图核实局部地物");
      check(map("status").textContent.includes("拟合点")&&map("status").textContent.includes("像素"),"缺少局部支撑口径");
      map("radius").value=0;map("apply").click();
      check(!map("radius").validity.valid&&!map("pane").hidden,"错误半径触发重算");
      map("radius").value=2048;map("apply").click();
      await wait(()=>!map("pane").hidden&&map("near-hint").textContent.includes("2048"),"按原图像素改变局部半径");
      choose(map("coverage"),"direct");
      await wait(()=>!map("pane").hidden&&map("status").textContent.includes("同对有直接拟合点"),"局部共同点分组");
      choose(map("mode"),"point");await wait(first,"局部拟合连接");
      first().click();await wait(()=>map("nearest"),"可回看同一版拟合地物");
      check(map("picked").textContent.includes("最近直接点"),"两端最近拟合距离");
      check(map("departure")?.innerText.includes("拟合点"),"缺少局部偏移依据");
      check(!map("near-csv").disabled,"缺少局部支撑导出");
      await shot("check-nearby");
      const oldClick=HTMLAnchorElement.prototype.click,oldCreate=URL.createObjectURL,stored=new Map();
      let csv,filename;
      try{
        URL.createObjectURL=function(blob){const url=oldCreate.call(URL,blob);stored.set(url,blob);return url;};
        HTMLAnchorElement.prototype.click=function(){filename=this.download;csv=stored.get(this.href);};
        map("near-csv").click();
        await wait(()=>csv||!map("near-csv").disabled,"按当前半径导出");
        check(csv&&filename.startsWith("camera-neighborhood-"),"局部支撑表未导出 "+map("near-hint").innerText);
        const records=(await csv.text()).trim().split(/\r?\n/);
        const n=Number(map("coverage").selectedOptions[0].textContent.split(" · ").at(-1).replaceAll(",",""));
        check(records.length===n+1&&records[0].includes("tune_distance_to_center_m")&&
          records.slice(1).every(v=>v.includes(",direct,")&&v.includes(",2048,")&&v.includes("not_evaluated")),
          "导出范围或用途错误 "+records.length+" / "+n);
        test.localRecords=n;
      }finally{HTMLAnchorElement.prototype.click=oldClick;URL.createObjectURL=oldCreate;}
      map("original").click();
      await wait(()=>panes().length===2,"核对局部调参点原片");
      await shot("check-nearby-tune");
      const toggleSpace=async(key,title)=>{
        const saved=panes()[0];
        choose(obs("space"),key);
        await wait(()=>panes().length===2&&panes()[0]!==saved||obs("hint").classList.contains("error"),title);
        check(!obs("hint").classList.contains("error")&&panes().length===2,title+" "+obs("hint").innerText);
        check(obs("content").scrollWidth<=obs("content").clientWidth+2,title+" 溢出");
      };
      check(!obs("space").options[1].disabled,"缺少实际正射记录 "+obs("note").innerText);
      await toggleSpace("ground","构网正射同范围");
      check(!obs("adjust").hidden&&!obs("blend").hidden&&obs("scale").innerText.includes("构网时两点相距")&&
        (obs("frames").innerText.match(/构网位置 X/g)||[]).length===2,"正射格网和位置");
      const zero=Array.from(panes(),image);
      await shot("check-ortho");
      obs("opacity").value=100;obs("opacity").dispatchEvent(new Event("input"));
      check(image(panes()[0]).some((v,i)=>v!==zero[0][i])&&image(panes()[1]).every((v,i)=>v===zero[1][i]),
        "仅左图叠加");
      obs("mark").click();
      const right=image(panes()[1]);
      check(image(panes()[0]).every((v,i)=>v===right[i]),"全叠加时原位像素不符");
      await toggleSpace("centered","构网正射分别居中");
      check(obs("blend").hidden&&obs("opacity").value==="0"&&!obs("mark").checked,"分窗不应叠加");
      obs("mark").click();await shot("check-ortho-center");
      await toggleSpace("native","切回原像");
      check(obs("adjust").hidden&&obs("title").textContent.includes("原像")&&!obs("frames").innerText.includes("正射列"),"原像返回");
      obs("close").click();
      await wait(()=>!obs("pair-dialog").open,"关闭调参点");
      map("nearest").click();
      await wait(()=>panes().length===2||obs("hint").classList.contains("error"),"拟合影像对照");
      check(panes().length===2&&obs("track").textContent.startsWith("拟合")&&
        obs("frames").innerText.includes("距调参地物")&&obs("residual").innerText.includes("半径内"),
        "原解同一地物两端 "+obs("hint").innerText);
      await shot("check-nearest-fit");
      await toggleSpace("ground","局部支撑拟合点的原构网正射");
      await shot("check-nearest-fit-ortho");
      obs("close").click();
      await wait(()=>!obs("pair-dialog").open&&!!map("original"),"返回调参位置");
      map("original").click();
      await wait(()=>panes().length===2,"重新核实原调参地物");
      check(obs("track").textContent.startsWith("调参")&&!obs("frames").innerText.includes("距调参地物"),"不可复用上次拟合点信息");
      obs("close").click();map("near").click();
      await wait(()=>!map("pane").hidden&&map("local").hidden,"关闭局部分组");
      check(!map("status").textContent.includes("附近有点")&&!map("nearest"),"仍显示旧筛选");
      map("close").click();
      await wait(()=>!map("dialog").open&&el("dialog").open,"返回复核窗口");
      if(el("envelope")){
        const details=el("envelope");details.open=true;
        choose(details.querySelector("select"),"cross");
        details.scrollIntoView({block:"end"});
        await shot("check-envelope");
        const sub=details.querySelector("tbody button");
        check(sub,"没有可复核的支撑分组");
        sub.click();
        await wait(()=>map("dialog").open&&!map("pane").hidden,"按拟合支撑定位");
        check(map("purpose").textContent.includes(sub.textContent),"支撑分组不对应");
        map("close").click();details.open=false;
        await wait(()=>!map("dialog").open,"返回分组");
      }
      choose(el("history"),f.expected);
      await wait(()=>!el("export").disabled,"旧结果不应被覆盖");
    }
    if(f.contrast){
      el("contrast").open=true;
      choose(el("first"),f.contrast);
      el("compare").click();
      await wait(()=>el("contrast-export")||el("changes").querySelector(".error"),"同点对比未响应");
      check(el("contrast-export"),"对照不可用 "+el("changes").textContent.slice(0,180));
      const changes=[...el("changes").querySelectorAll("tbody tr")].map(tr=>tr.cells[4].innerText);
      check(!changes.some(text=>text==="+0"||text==="-0"),"出现带符号的零差值");
      check(window.jointSupport.difference(.00032)==="+0.00032"&&window.jointSupport.difference(-1e-8)==="≈0","小差值显示");
      const record=el("changes").querySelector("tbody tr").cells;
      check(record[1].innerText.split("/")[0].trim()===String(f.comparison.common)&&
        Math.abs(Number(record[4].innerText)-f.comparison.delta_rmse)<.00051,"同点对比口径不符");
      el("contrast").scrollIntoView({block:"start"});
      await shot("compare-cameras");
      check(el("scroll").scrollWidth<=el("scroll").clientWidth+1,"对比窗口超宽");
      if(f.comparison.common){
        const map=k=>$("jsup-"+k);
        el("contrast-map").click();
        const plotted=where=>map("dialog").open&&!map("pane").hidden&&
          map("map").querySelector(".ol-viewport")&&map("status").textContent.includes(where+" 版位置");
        await wait(()=>plotted("B")||map("message").classList.contains("error"),"定位 B 版位置");
        check(plotted("B")&&!map("changes").hidden&&map("scope").hidden,"地图对照未显示 "+map("message").textContent);
        await shot("compare-map");
        choose(map("mode"),"cell");
        const selectCell=map("results").querySelector("tbody button[data-cell]");
        const chosen=selectCell.innerText;
        selectCell.click();
        await wait(()=>plotted("B")&&map("cell-back")&&!map("cell-fit").hidden,"B 版网格统计");
        check(map("status").innerText.includes(chosen),"选格与统计不对应");
        const sorted=()=>[...map("results").querySelectorAll("tbody tr td:last-child [data-numeric]")].map(n=>+n.dataset.numeric);
        const desc=sorted();
        check(desc.length&&desc.every((v,i)=>!i||v<=desc[i-1]),"量测未按实际差值降序");
        map("results").querySelector("thead th:last-child button").click();
        const asc=sorted();
        check(asc.length&&asc.every((v,i)=>!i||v>=asc[i-1]),"量测未按实际差值升序");
        await shot("compare-cell");
        choose(map("location"),"A");
        await wait(()=>!map("pane").hidden&&map("cell-back"),"A 版格内对照");
        check(map("status").innerText.includes(chosen),"切换版本时网格位置变化");
        map("cell-back").click();
        await wait(()=>plotted("A")&&map("mode").value==="cell","A 版位置");
        choose(map("mode"),"edge");
        const first=()=>map("results").querySelector("tbody button");
        first().click();
        await wait(()=>plotted("A")&&map("mode").value==="point"&&first(),"对比按像对定位");
        first().click();
        await wait(()=>map("picked").textContent.includes("A 版位置")&&map("original"),"定位参照量测");
        await shot("compare-map-A");
        map("original").click();
        await wait(()=>$("jobs-frames").querySelectorAll("canvas").length===2,"参照端核验原像");
        check($("jobs-frames").textContent.includes("A 版位置"),"未说明参照版坐标来源");
        $("jobs-close").click();
        await wait(()=>!$("jobs-pair-dialog").open,"返回配对地图");
        map("close").click();
        await wait(()=>!map("dialog").open&&el("contrast").open,"返回相机对比");
      }
      if(f.comparison.longer){
        const d=el("longer");
        d.open=true;d.scrollIntoView({block:"start"});
        await shot("compare-tracks");
        d.querySelector("button").click();
        await wait(()=>$("jobs-frames").querySelectorAll("canvas").length===2,"对比地物原像");
        check($("jobs-residual").textContent.includes("A ")&&$("jobs-residual").textContent.includes("B "),"原像没有两版误差");
        await shot("compare-patches");
        $("jobs-close").click();
        await wait(()=>!$("jobs-pair-dialog").open&&el("contrast").open,"返回对比");
      }
    }
    const wrong=[...el("source").options].find(o=>o.textContent.includes("不符"));
    if(wrong){
      choose(el("source"),wrong.value);
      check(el("start").disabled&&el("check").disabled&&el("preview").classList.contains("error"),"分区不符仍可提交");
    }
    el("results").querySelector("details").open=true;
    el("scroll").scrollTop=el("scroll").scrollHeight;
    await shot("check-support");
    const click=HTMLAnchorElement.prototype.click,create=URL.createObjectURL,blobs=new Map();
    try{
      let fetched,name;
      URL.createObjectURL=function(blob){const url=create.call(URL,blob);blobs.set(url,blob);return url;};
      HTMLAnchorElement.prototype.click=function(){name=this.download;fetched=blobs.get(this.href);};
      if(f.fine){
        el("fine-export").click();
        await wait(()=>fetched,"导出重测明细");
        const rows=(await fetched.text()).trim().split(/\r?\n/);
        check(rows.length===f.fine.total+1&&rows[0].includes("reverse_b_line_1based")&&
          rows.slice(1).every(r=>r.includes(",tune,")&&r.includes(f.fine.run)&&r.includes("not_evaluated")),"原始和双向重测导出不完整");
        fetched=null;
      }
      if(f.contrast){
        el("contrast-export").click();
        await wait(()=>fetched,"获取同点对比 CSV");
        check(name==="camera-contrast-"+f.cameras.map(k=>k.slice(0,8)).join("-")+".csv","对比文件名不符");
        const contrast=await fetched.text();
        check(contrast.includes("common_delta_length_B_minus_A_m")&&contrast.includes("not_evaluated")&&
          contrast.trim().split("\n").length===f.comparison.total+1,"对比逐点表口径不符");
        fetched=null;test.common=f.comparison.common;
        await wait(()=>!el("export").disabled,"对比导出状态未恢复");
      }
      el("export").click();
      await wait(()=>fetched,"获取逐点 CSV");
      check(name==="camera-review-"+f.expected.slice(0,8)+".csv","下载名称不符");
      const text=await fetched.text();
      check(text.includes("sample_b_1based")&&text.includes("adjusted_dy_m")&&!text.includes(",check,")&&
          text.trim().split("\n").length>f.n,"逐点表口径");
    }finally{HTMLAnchorElement.prototype.click=click;URL.createObjectURL=create;}
    el("close").click();await wait(()=>!el("dialog").open,"关闭复核");
    c("replay").click();await wait(()=>el("dialog").open&&!el("export").disabled,"重开复核");
    check(el("start").disabled,"核对状态不应跨会话沿用");
    test.records=f.n;test.ok=true;
  }catch(e){test.error=String(e);test.stack=e.stack;}
  test.done=true;
})();
