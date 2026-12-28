(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture;
  const c=k=>$("cn-"+k),j=k=>$("jnt-"+k);
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  function check(v,label){if(!v)throw Error([label,c("message").textContent,j("hint").textContent,j("detail").textContent.slice(0,180)].join(" | "));}
  async function until(fn,text,n=350){
    for(let i=0;i<n;i++){if(fn())return;await sleep(100);}
    check(false,text);
  }
  const change=(field,value)=>{field.value=value;field.dispatchEvent(new Event("input",{bubbles:true}));field.dispatchEvent(new Event("change"));};
  async function capture(name){
    await sleep(350);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截图失败");}
  }
  try{
    await openTask(f.task);
    if(f.csv){
      window.controlUI.useInputs(f.ids);
      await until(()=>c("chosen").children.length===3&&!c("import").disabled,"原像带入");
      c("import-box").open=true;
      const files=new DataTransfer();files.items.add(new File([f.csv],"ties.csv",{type:"text/csv"}));
      c("import-file").files=files.files;c("import-file").dispatchEvent(new Event("change",{bubbles:true}));c("import").click();
    }else window.controlUI.showVersion({run_id:f.run,version:f.version});
    await until(()=>!c("review").hidden&&!c("bundle").disabled&&c("summary").textContent.includes("终检"),"控制网未导入",800);
    if(f.survey){
      const m=k=>$("cme-"+k);
      await until(()=>!c("edits").disabled,"地控量测不可用");
      if(!c("records").open)c("record-label").click();
      check(c("records").open&&!c("records").hidden,"地控量测记录不可见");
      change(c("edit-search"),"k0000");change(c("edits"),"k0000");
      await until(()=>m("dialog").open,"单景三维地控无法打开");
      check(m("kind").value==="xyz"&&m("connection").textContent.includes("单景三维"),"地控角色");
      const field=m("ground").querySelector('[data-key="height_m"]'),old=field.value;
      change(field,"51.5");m("review").click();
      await until(()=>!m("save").disabled,"地控检查失败");
      m("undo").click();
      check(m("review").disabled&&field.value===old,"地控撤销");
      m("redo").click();check(field.value==="51.5","重做失败");m("undo").click();
      check(m("scroll").scrollWidth<=m("scroll").clientWidth+1,"地控界面溢出");
      await capture("survey-edit");
      m("close").click();await until(()=>!m("dialog").open,"关闭编辑");
    }
    c("bundle").click();await until(()=>j("dialog").open,"平差界面");
    if(f.changed){
      const control=c("summary").querySelector(".cn-source-review");
      check(control&&c("bundle").textContent.includes("记录"),"旧控制网未提示来源变化");
      await until(()=>j("history").options.length,"读取历史相机版本");
      if(j("history").value!==f.solution)change(j("history"),f.solution);
      const notice=()=>j("detail").querySelector(".cn-source-review");
      await until(notice,"平差记录没有指出变化的原片");
      notice().querySelector("summary").click();
      check(f.changed.every(file=>notice().innerText.includes(file)&&control.textContent.includes(file)),"来源不完整");
      check(!j("next")&&j("preview").disabled&&j("start").disabled,"已失效来源仍可直接带入或解算");
      check(j("dialog").scrollWidth<=j("dialog").clientWidth+1,"来源信息横向溢出");
      await capture("joint-stale");j("close").click();control.open=true;
      await capture("network-stale");state.changed=f.changed.length;state.ok=true;return;
    }
    if(f.survey){
      check(j("model-note").textContent.includes("协方差")&&j("control-note").textContent.includes("单景三维"),"未说明外部地控和量测权重");
      change(j("solver"),"jigsaw");
      check(!j("model-warning").hidden&&j("model-note").textContent.includes("统一加权"),"误示 Jigsaw 可用拟合地控");
      change(j("solver"),"height");
      change(j("apply"),"unconstrained");
      check(j("control-note").textContent.includes("仅用多景同名点")&&!j("model-warning").hidden,"未说明无约束对照限制");
      change(j("apply"),"constrained");
      check(j("model-warning").hidden,"切回有约束解未清除旧提示");
    }
    if(f.csv){
      await until(()=>!j("preview").disabled,"等候平差记录可用");
      j("preview").click();
      await until(()=>j("hint").textContent.includes("各景形状面不同"),"缺少地形冲突提示");
      change(j("surface"),"0");change(j("anchors"),"1");j("preview").click();
      await until(()=>!j("start").disabled,"三景检查");
      await capture("joint-inputs");
      change(j("anchors"),"1,2");check(j("start").disabled,"修改参数未失效");
      j("preview").click();await until(()=>j("hint").textContent.includes("一个锚景"),"锚景约束未核查");
      change(j("anchors"),"1");j("preview").click();
      await until(()=>!j("start").disabled,"重查");
      j("start").click();await until(()=>!j("cancel").hidden,"后台监控");
      j("close").click();await sleep(300);
      c("bundle").click();
    }
    if(f.height){
      await until(()=>[...j("history").options].some(o=>o.value===f.height),"没有仅高程解");
      if(f.transverse){
        change(j("history"),f.failure);
        const alternate=()=>[...j("detail").querySelectorAll("button")].find(b=>b.textContent.startsWith("试用视线垂面"));
        await until(alternate,"失败记录没有降参入口");
        alternate().click();
        await until(()=>j("collection").value,"读取历史约束版本");
        check(j("motion").value==="transverse"&&j("seed").value==="shape"&&j("camera_limit_m").valueAsNumber===150,"切换方案丢失");
        check(!j("frame").checked&&j("start").disabled,"切换后没有清除确认");
        await capture("transverse-settings");
        j("records").click();
      }
      change(j("history"),f.height);
      await until(()=>j("height-result")?.textContent.includes("第三景留出预测"),"缺少高程诊断");
      if(f.transverse){
        const report=j("height-result").textContent;
        for(const text of ["视线垂面","形状面交点","同点三维秩","三维条件数","只显示诊断","试算值","已拒绝"])
          check(report.includes(text),"缺少诊断 "+text);
        j("height-result").scrollIntoView();
        await capture("transverse-report");
      }else if(f.survey)check(j("height-result").textContent.includes("外部地控检核")&&j("height-result").textContent.includes("终检 / 31"),"地控检验");
      else check(j("height-result").textContent.includes("208 / 208")&&j("height-result").textContent.includes("未检验"),"共同样本与限制");
      check(!j("dialog").querySelector("form").contains(j("height-result")),"报告归属");
      check(j("dialog").scrollWidth<=j("dialog").clientWidth+2,"报告横向溢出");
      if(f.pairs){
        const p=key=>$("prod-"+key),a=key=>p("pair-"+key);
        j("next").open=true;
        for(const box of j("next").querySelectorAll('input[type="checkbox"]'))box.click();
        change(j("target"),"multi");j("use").click();
        await until(()=>!j("dialog").open&&a("add")&&!a("batch").hidden,"多像对入口");
        check(p("crop-mode").disabled&&p("bundle").disabled&&!p("bundle").checked&&!p("trial-line").hidden,"多像对需锁定已改正相机并允许小窗试匹配");
        change(a("left"),f.ids[1]);change(a("right"),f.ids[2]);a("add").click();
        change(a("left"),f.ids[2]);
        check([...a("right").options].find(o=>o.value===f.ids[1]).disabled,"重复组对未拦截");
        change(a("left"),f.ids[0]);change(a("right"),f.ids[1]);change(a("role"),"0");
        a("threshold").value=20;a("add").click();
        check(a("totals").textContent.includes("备用 1")&&a("totals").textContent.includes("3 / 3"),"主备与共景");
        const rows=()=>a("batch").querySelectorAll(".pp-row");
        rows()[0].querySelector('[aria-label^="移除"]').click();
        check(rows().length===2,"备用对丢失");
        rows()[1].querySelector("button").click();
        change(p("res"),"10");change(p("margin"),"192");
        if(!p("cal").checked)p("cal").click();
        await capture("pairs-draft");
        p("plan").click();
        await until(()=>!p("start").disabled||p("hint").classList.contains("error"),"分组检查超时",1800);
        check(!p("start").disabled&&p("plan-body").textContent.includes("2 主对")&&p("plan-body").textContent.includes("ASP 月固平移"),p("hint").textContent);
        rows()[1].querySelector('[aria-label^="交换"]').click();
        check(p("start").disabled,"左右片互换后仍可启动");
        window.workbenchView.show("results-panel");
        await until(()=>[...p("runs").options].some(o=>o.value===f.pairs),"无法查看批次");
        change(p("runs"),f.pairs);
        await until(()=>a("state").querySelectorAll(".pp-row").length===2,"未列出两对的进度");
        check(a("state").textContent.includes("共享观测"),"缺少相关性标记");
        await capture("pairs-result");
        if(a("state").querySelector("button")?.textContent==="查看 DEM"){
          a("state").querySelector("button").click();
          check(document.activeElement.id.startsWith("prod-result-dem-"),"未定位到 DEM");
        }
        if(f.fusion){
          const t=key=>$("tf-"+key);
          t("open").click();
          await until(()=>t("dialog").open,"没有融合配置");
          check(!t("fill").checked&&t("fill").disabled&&!t("use").checked&&t("interpolate_m").value==="0","补缺默认状态");
          t("none").click();check(t("check").disabled,"无有效像对仍可检查");
          t("all").click();change(t("conflict_m"),"10");
          change(t("min_angle"),"5");change(t("min_points"),"2");
          change(t("maximum_lr"),"1");change(t("maximum_ray_error"),"3");
          check(t("dialog").scrollWidth<=t("dialog").clientWidth+1,"融合设置横向溢出");
          await capture("fusion-settings");
          t("check").click();
          await until(()=>!t("start").disabled||t("message").classList.contains("error"),"融合方案未返回",1000);
          check(!t("start").disabled,t("message").textContent);
          change(t("conflict_m"),"12");
          check(t("start").disabled,"修改门槛后应重新检查");
          t("close").click();change(p("runs"),f.fusion);
          await until(()=>p("results").textContent.includes("纯立体")&&p("results").textContent.includes("插值"),"缺少融合结果");
          check(p("results").textContent.includes("实际高程精度待检")&&$("tf-parent"),"模型估算的验证状态");
          p("results").querySelector("details").open=true;
          p("results").scrollIntoView({block:"start"});
          await capture("fusion-result");
          if(f.projection){
            const d=k=>$("dt-"+k);
            d("ortho").click();
            await until(()=>d("dialog").open,"没有重新正射设置");
            check(d("surface").value==="product","默认最终地形");
            d("none").click();check(d("check").disabled,"零影像仍可检查");
            d("all").click();change(d("resolution"),4);change(d("trace"),120);
            change(d("surface"),"stereo");
            await capture("projection-settings");
            d("check").click();
            await until(()=>!d("start").disabled||d("message").classList.contains("error"),"正射方案未返回");
            check(!d("start").disabled,d("message").textContent);
            change(d("surface"),"product");check(d("start").disabled,"改变地形后缺少重检");
            d("close").click();change(p("runs"),f.projection);
            await until(()=>p("results").textContent.includes("受补缺影响"),"缺少实测正射支撑和核宽");
            check(p("results").textContent.includes("遮挡风险"),"缺少遮挡信息");
            p("results").scrollIntoView({block:"start"});await capture("projection-result");
            if(f.dom){
              $("df-open").click();
              await until(()=>d("dialog").open,"缺少融合设置");
              check(!d("fallback").checked,"回退未默认关闭");
              d("none").click();check(d("check").disabled,"未选择正射仍能计算");
              d("all").click();
              if(f.adaptive){
                change(d("blend"),"adaptive");
                check(!$("df-adaptive-note").hidden,"接缝精修说明缺失");
              }
              await capture("dom-settings");
              const editor=document.querySelector(".df-manual"),canvas=$("df-canvas");
              editor.open=true;
              await until(()=>!canvas.hidden,"正射快览未返回");
              canvas.scrollIntoView({block:"center"});await sleep(320);
              const rect=canvas.getBoundingClientRect();
              for(const [x,y] of [[.24,.14],[.52,.26],[.4,.34],[.25,.37]]){
                canvas.dispatchEvent(new MouseEvent("click",{bubbles:true,clientX:rect.left+x*rect.width,clientY:rect.top+y*rect.height}));
              }
              $("df-undo").click();$("df-add").click();
              check(editor.querySelector("li")?.textContent.includes("只用"),"未应用局部锁定");
              await capture("dom-seam");
              d("check").click();
              await until(()=>!d("start").disabled||d("message").classList.contains("error"),"融合检查无响应");
              check(!d("start").disabled,d("message").textContent);
              editor.querySelector("li button").click();
              check(d("start").disabled,"删除选区后未作废计划");
              d("close").click();change(p("runs"),f.dom);
              await until(()=>p("results").textContent.includes("相对配准实测"),"显示图检查结果");
              check(!p("results").querySelector("[data-register]"),"显示图不能登记为定量图");
              p("results").querySelector("details").open=true;p("results").scrollIntoView({block:"start"});
              if(f.adaptive){
                const panel=$("df-edge-review");
                check(panel?.textContent.includes("并集"),"未显示新旧接缝同位置核对");
                panel.open=true;
                panel.scrollIntoView({block:"center"});
              }
              await capture("dom-result");
              $("df-open").click();
              await until(()=>d("dialog").open,"重开接缝");
              check(d("start").disabled&&d("blend").value===(f.adaptive?"adaptive":"multiscale"),"重开未保留原方案");
              d("close").click();
              t("parent").click();
              await until(()=>p("runs").value===f.projection&&p("results").textContent.includes("受补缺影响"),"返回上游正射");
            }
            t("parent").click();
            await until(()=>p("runs").value===f.fusion&&document.querySelector(".hc-open"),"重新正射返回上游");
          }
          if(f.inspection){
            const h=key=>$("hc-"+key);
            document.querySelector(".hc-open").click();
            await until(()=>h("dialog").open&&!h("fields").disabled,"没有检验设置");
            check(h("queue").hidden&&h("start").hidden&&!h("check").hidden,"应先检查方案");
            const select=(key,v)=>{h(key).value=v;h(key).dispatchEvent(new Event("change",{bubbles:true}));};
            select("kind","external");h("survey").open=true;
            await until(()=>!h("freeze").hidden,"请先导入点表");
            check(h("check").hidden&&h("options").hidden,"导入时混入旧点表");
            const sample=bytes=>{
              const files=new DataTransfer();
              files.items.add(new File([bytes],"检核.csv",{type:"text/csv"}));
              h("file").files=files.files;h("file").dispatchEvent(new Event("change",{bubbles:true}));
            };
            sample(new Uint8Array([0xff,0x81]));
            h("frame").click();h("independent").click();h("freeze").click();
            check(h("message").textContent.includes("资料版本"),"缺少来源不应直接冻结为独立点");
            change(h("source"),"模拟");change(h("version"),"v1");
            check(!h("independent").checked,"填写来源后要重新核实独立性");
            h("freeze").click();
            await until(()=>!h("fields").disabled,"读取无效编码");
            check(h("message").textContent.includes("UTF-8"),"应解释如何另存点表 "+h("message").textContent);
            h("independent").click();sample("invalid");
            check(!h("frame").checked&&!h("independent").checked&&!h("source").value&&!h("version").value,
              "替换点表不得沿用上一份来源或声明");
            await capture("inspection-import");
            h("clear").click();select("kind","laser");
            change(h("data"),f.collection);
            check(!h("check").disabled&&h("role").value==="tune","应先调参验证");
            change(h("role"),"check");
            check(h("check").disabled&&!h("confirm").checked,"终检不能默认确认");
            change(h("role"),"tune");change(h("diameter"),"5");change(h("alert"),"10");
            await capture("inspection-settings");
            h("check").click();
            await until(()=>!h("start").disabled||h("message").classList.contains("error"),"检查超时");
            check(!h("start").disabled,h("message").textContent);
            check(h("check").hidden&&!h("queue").hidden&&!h("start").hidden,"预检通过显示启动选择");
            check(h("dialog").scrollWidth<=h("dialog").clientWidth+1,"检验横向溢出");
            change(h("alert"),"20");check(h("start").disabled&&h("start").hidden&&!h("check").hidden,"修改警戒值后需重新检查");
            h("close").click();change(p("runs"),f.inspection);
            await until(()=>document.querySelector(".hc-report"),"缺少检验结果");
            const report=document.querySelector(".hc-report");
            check(report.textContent.includes("全域绝对精度待核验")&&report.textContent.includes("点覆盖率不代表面积覆盖率")&&
              !report.querySelector("[data-register]"),"缺少精度与覆盖范围限制，或错误允许登记");
            report.querySelector("details").open=true;
            report.scrollIntoView({block:"start"});
            await capture("inspection-report");
            check(report.scrollWidth<=report.clientWidth+1,"检验详情横向溢出");
            t("parent").click();
            await until(()=>p("runs").value===f.fusion&&document.querySelector(".hc-open"),"返回融合产品");
          }
          t("parent").click();
          await until(()=>p("runs").value===f.pairs&&a("state").querySelectorAll(".pp-row").length===2,"关联上游运行");
        }
        state.ok=true;return;
      }
      await capture("height-report");
      if(f.survey){j("height-result").querySelector(".jnt-survey").scrollIntoView();await capture("survey-table");}
      const original=HTMLAnchorElement.prototype.click,download=[];
      HTMLAnchorElement.prototype.click=function(){download.push(this.download);};
      try{
        for(const title of [f.survey?"导出地控残差":"导出高程支撑","导出第三景预测"]){
          const btn=[...j("detail").querySelectorAll("button")].find(b=>b.textContent===title);
          const n=download.length;btn.click();await until(()=>download.length>n,"报告导出失败");
        }
      }finally{HTMLAnchorElement.prototype.click=original;}
      const reuse=[...j("detail").querySelectorAll("button")].find(b=>b.textContent==="沿用参数");
      check(reuse?.getClientRects().length&&!reuse.disabled,"缺少沿用参数入口");
      reuse.click();
      await until(()=>j("solver").value==="height"&&(f.survey?j("controls").value==="external"&&j("collection").disabled:j("collection").value),"沿用仅高程参数");
      check(!j("frame").checked&&!j("vertical").hidden,"需重新核对框架");
      await capture("height-inputs");
      j("frame").click();
      j("preview").click();await until(()=>!j("start").disabled,"检查方案失败");
      if(f.transverse){
        check(j("review").textContent.includes("视线方向固定为零")&&j("review").textContent.includes("相机上限"),"未复用视线垂面设置");
        check(j("review").textContent.includes("隔离终检"),"控制组范围不清晰");
        change(j("motion"),"xyz");check(j("start").disabled,"更改平移分量仍可运行");
        change(j("motion"),"transverse");
        j("preview").click();await until(()=>!j("start").disabled,"重新核对参数失败");
      }
      if(f.survey){
        check(j("review").textContent.includes("外部地控拟合"),"未列出地控用途");
        change(j("controls"),"combined");
        check(j("start").disabled&&!j("frame").checked&&!j("collection").disabled,"切换地控未失效");
      }else{
      check(j("review").textContent.includes("隔离终检"),"控制组范围不清晰");
      change(j("min_orbits"),"1");check(j("start").disabled,"参数未失效");
      j("laser").click();await until(()=>$("lx-dialog").open,"取点入口");
      await sleep(450);$("lx-close").click();
      await until(()=>!j("frame").checked,"激光点切换未清除确认");
      }
      j("records").click();change(j("history"),f.height);
      await until(()=>j("height-result")&&j("next"),"重开高度版");
      j("next").open=true;
      for(const v of [...j("next").querySelectorAll('input[type="checkbox"]')].slice(0,2))v.click();
      change(j("target"),"stereo_dom");j("use").click();
      await until(()=>!j("dialog").open&&!$("prod-solution").hidden,"带入高程版相机");
      check($("prod-bundle").disabled&&!$("prod-bundle").checked&&$("prod-solution").textContent.includes(f.height.slice(0,8)),"重复改正或版本丢失");
      state.ok=true;return;
    }
    await until(()=>j("metrics")?.textContent.includes("Jigsaw"),"未生成结果",1500);
    const joint=[...j("history").options].find(o=>o.textContent.includes("整网联合")&&o.textContent.includes("已完成"));
    if(j("history").value!==joint.value){
      change(j("history"),joint.value);
      await until(()=>j("metrics")?.textContent.includes("Jigsaw"),"整网历史版本");
    }
    change(j("zone"),"cross");await sleep(100);
    state.measures=j("metrics").textContent;
    check(state.measures.includes(f.ids.length===3?"1.136":"1.464"),"与存档不符");
    check(j("dialog").scrollWidth<=j("dialog").clientWidth+2,"对话框横向溢出");
    check(j("close").getBoundingClientRect().top>0,"关闭按钮不可见");
    await capture("joint-report");
    const original=HTMLAnchorElement.prototype.click,download=[];
    HTMLAnchorElement.prototype.click=function(){download.push(this.download);};
    try{
      const btn=[...j("detail").querySelectorAll("button")].find(b=>b.textContent==="导出逐点平面差");
      btn.click();await until(()=>download.length,"导出失败");
    }finally{HTMLAnchorElement.prototype.click=original;}
    if(f.ids.length===35){
      j("compare").open=true;
      change(j("other"),[...j("other").options].find(o=>o.textContent.includes("传感器分网")).value);
      j("run-compare").click();
      await until(()=>j("comparison").textContent.includes("48.714"),"对照组计算");
      for(const s of ["191 / 224","1.453","1.024"])check(j("comparison").textContent.includes(s),"留出配对 "+s);
      j("compare").scrollIntoView({block:"center"});await capture("joint-comparison");
    }
    change(j("purpose"),"fit");check(j("metrics").textContent.includes("拟合"),"样本类型");
    j("next").open=true;
    const inputs=[...j("next").querySelectorAll('input[type="checkbox"]')];
    check(inputs.length===f.ids.length&&j("use").disabled,"相机带入不默认勾选");
    for(const input of inputs.slice(0,3))input.click();
    change(j("target"),"dem");j("use").click();
    check(j("hint").textContent.includes("同源")||j("hint").textContent.includes("两幅"),"拦截不合法像对");
    change(j("target"),"camera");j("use").click();
    await until(()=>!j("dialog").open&&!$("prod-solution").hidden,"带入联合版");
    check(!$("prod-bundle").checked&&$("prod-bundle").disabled,"防重复改正");
    check($("prod-solution").textContent.includes(joint.value.slice(0,8))&&window.productionUI.auxiliaryInputs().ids.length===3,"版本和影像核对");
    await capture("joint-camera");
    $("prod-solution").querySelector("button").click();
    check($("prod-solution").hidden,"解除绑定");state.ok=true;
  }catch(error){state.error=error.message+" / "+error.stack;}
  finally{state.done=true;}
})();void 0;
