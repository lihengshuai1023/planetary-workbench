(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const el=id=>$("cn-"+id),delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,step,n=650){
    t.stage=step;
    for(let i=0;i<n;i++){if(check())return;await delay(100);}
    throw Error(step+" / "+[el("message"),el("stage"),el("crater-status"),$("prod-error"),$("prod-runs")].map(q=>q?.tagName==="SELECT"?q.value:q?.textContent).join("|"));
  }
  const snap=async key=>{
    await delay(500);
    if(fixture.snapshots){t.capture=key;await wait(()=>!t.capture,"截图 "+key);}
  };
  function assert(v,m){if(!v)throw Error(m);}
  try{
    await openTask(fixture.task);
    const handoff=$("prod-ground-network");
    // 多个正射版本并存时，检测表仅对应绑定时的版本。
    if(fixture.production)await window.productionUI.showRun(fixture.production);
    else document.querySelector("[data-section=results-panel]").click();
    await wait(()=>!handoff.hidden&&!handoff.disabled,"正射运行");
    handoff.click();
    await wait(()=>el("guided").checked&&el("chosen").children.length===3&&!el("plan").disabled,"带入正射与相机");
    if(fixture.production)assert(el("ground-info").textContent.includes(fixture.production.slice(0,8)),"构网正射与检测表来源不符");
    assert(el("normal").hidden&&el("import-box").hidden,"模式隔离");
    el("ground-search").value="168";
    el("craters").open=true;
    el("crater-load").click();
    const files=()=>[...el("crater-files").children];
    await wait(()=>files().length===3&&!el("crater-detect").disabled,"正射图清单");
    el("craters").scrollIntoView({block:"center"});
    const first=files()[0],csv=new DataTransfer(),pairs=new DataTransfer();
    first.querySelector("select").value="manual";
    first.querySelector("select").dispatchEvent(new Event("change"));
    csv.items.add(new File([fixture.tables[0].text],fixture.tables[0].name,{type:"text/csv"}));
    first.querySelector("input").files=csv.files;
    first.querySelector("input").dispatchEvent(new Event("change"));
    pairs.items.add(new File(["header"],"地形 匹配.csv",{type:"text/csv"}));
    el("ground-file").files=pairs.files;
    el("ground-file").dispatchEvent(new Event("change"));
    await snap("crater-launch");
    el("crater-detect").click();
    await wait(()=>!$("cmd-ground-back").hidden&&($("cmd-param-IMAGES")||$("cmd-message").classList.contains("error")),"读取检测参数",600);
    assert($("cmd-param-IMAGES")?.textContent.includes("3 个文件"),"正射文件未带入 "+$("cmd-message").textContent+" "+$("cmd-param-IMAGES")?.textContent);
    assert($("cmd-message").textContent.includes("已带入 3 景"),"缺少操作提示");
    await snap("crater-command");$("cmd-ground-back").click();
    await wait(()=>el("craters").open&&files().length===3&&!el("crater-load").disabled,"返回构网设置");
    assert(el("ground-search").value==="168","参数丢失");
    assert(el("ground-file").files[0]?.name==="地形 匹配.csv","匹配表丢失");
    assert(files()[0].querySelector(".cn-table-name span").textContent===fixture.tables[0].name,"手动检测表丢失");
    el("ground-remove").click();
    assert(!el("ground-file").files.length,"移除未清空匹配表");
    for(const [i,r] of files().entries()){
      const entry=fixture.tables[i];
      assert(r.querySelector("label").title.includes(entry.sha),"正射版本丢失");
      const select=r.querySelector("select"),file=r.querySelector("input");
      select.value="manual";select.dispatchEvent(new Event("change"));
      if(entry.old){
        const previous=r.querySelectorAll("select")[1];
        previous.value=entry.old;previous.dispatchEvent(new Event("change"));
        assert(previous.selectedIndex>0,"未提供历史检测底图");
      }
      const dt=new DataTransfer();
      dt.items.add(new File([entry.text],entry.name,{type:"text/csv"}));
      file.files=dt.files;file.dispatchEvent(new Event("change"));
    }
    assert(!el("crater-settings").hidden&&!el("crater-confirm-row").hidden,"缺少参数或核实入口");
    el("plan").click();
    await wait(()=>el("message").textContent.includes("勾选确认"),"阻止未确认表");
    assert(!el("report").open,"未核实的输入被接受");
    el("guided").click();el("guided").click();
    assert(files().every(r=>r.querySelector("input").files.length===1),"切换辅助构网丢失检测表");
    el("crater-load").click();
    await wait(()=>!el("crater-load").disabled,"刷新检测记录");
    assert(files().every(r=>r.querySelector("input").files.length===1),"刷新丢失导入的表");
    el("crater-confirm").click();
    el("crater-confirm-row").scrollIntoView({block:"center"});await snap("crater-bound");
    const panel=el("setup");
    assert(el("crater-files").scrollWidth<=el("crater-files").clientWidth+2,"影像行横向裁切 "+[el("crater-files").clientWidth,el("crater-files").scrollWidth,
      ...[...files()[0].querySelectorAll("*")].map(n=>[n.nodeName,n.clientWidth,n.scrollWidth,Math.round(n.getBoundingClientRect().right)])]);
    assert(panel.scrollWidth<=panel.clientWidth+2,"构网设置横向裁切 "+[panel.scrollWidth,panel.clientWidth]);
    if(fixture.tables[0].old)el("start").click();else el("plan").click();
    await wait(()=>el("report").open,"核验检测表",1000);
    const message=el("report-body").textContent;
    assert(message.includes("撞击坑检测表 3 景")&&fixture.tables.every(f=>message.includes(f.sha.slice(0,10))),"预览缺来源");
    assert(message.includes("共同有值 / 拟合纹理")&&message.includes("跨源 2 对"),"正射纹理摘要或跨源分类缺失 "+message.slice(-500));
    const filter=el("report-body").querySelector('[aria-label="筛选连接范围"]');
    filter.value="cross";filter.dispatchEvent(new Event("change"));
    assert(el("report-body").textContent.includes("2 对 · 第 1 页"),"未按跨源筛选");
    filter.value="";filter.dispatchEvent(new Event("change"));
    if(fixture.tables[0].old)assert(message.includes("局部位移中位数")&&message.includes("115.89"),"复核位移缺失");
    assert(el("report").scrollWidth<=el("report").clientWidth+2,"方案横向溢出");
    await snap("crater-preview");
    el("report-close").click();
    el("crater-clear").click();
    assert(el("crater-settings").hidden&&el("crater-confirm-row").hidden,"清除后仍启用检测表");
    t.summary=message.slice(0,320);t.ok=true;
  }catch(e){t.error=e.message+" / "+e.stack;}
  finally{t.done=true;}
})();void 0;
