(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture,originalConfirm=window.confirm;
  const check=(ok,msg)=>{if(!ok)throw Error(msg);};
  const click=id=>$(id).click();
  const wait=async fn=>{
    for(let i=0;i<120;i++){if(fn())return;await new Promise(resolve=>setTimeout(resolve,40));}
    throw Error($("an-message").textContent+" / "+$("an-count").textContent+" / "+$("an-scope").textContent);
  };
  async function screen(kind,count){
    const source=$("an-source");
    source.value=kind;
    source.dispatchEvent(new Event("input",{bubbles:true}));
    click("an-review");
    await wait(()=>!$("an-close").disabled&&!$("an-results").hidden&&$("an-count").textContent.includes("读取 "+count+" 景"));
    check($("an-select-all").hidden&&!$("an-list").querySelector(".an-scene input"),"从处理页核对时不能误改目录");
  }
  try{
    await openTask(fixture.task);
    const openLocal=(expected,count)=>{
      click("local-pairs");
      check($("analysis-dialog").open&&$("an-source").value===expected&&
        $("an-scope").textContent.includes(count+" 景"),"本地入口范围没有跟随勾选");
    };
    const setLocal=async ids=>{
      await api("tasks/"+fixture.task+"/selection","PUT",{ids});
      await loadCatalog();
    };
    openLocal("local-selected",3);
    click("an-review");
    await wait(()=>!$("an-close").disabled&&!$("an-results").hidden&&$("an-count").textContent.includes("读取 3 景"));
    $("an-source").value="local";
    $("an-source").dispatchEvent(new Event("input",{bubbles:true}));
    click("an-close");
    openLocal("local",4);click("an-close"); // 保留本人选择的全部范围。
    await setLocal([...fixture.ids,fixture.selected.at(-1)]);
    openLocal("local-selected",3);click("an-close"); // 数量不变，已换景。
    await setLocal([fixture.ids[0]]);
    openLocal("local",4);click("an-close");
    await setLocal(fixture.no_outline);
    openLocal("local-selected",2);
    click("an-review");
    await wait(()=>!$("an-close").disabled&&!$("an-results").hidden);
    const notes=$("an-skipped"),go=notes.querySelector("button");
    check(notes.textContent.includes("缺少足迹 2 景")&&!notes.textContent.includes("请先补选")&&
      $("an-count").textContent.includes("暂无法配对")&&go,"缺少足迹不代表两景无重叠");
    await setLocal(fixture.ids);
    go.click();
    check($("analysis-dialog").open&&$("an-message").textContent.includes("勾选已变化"),"勾选已更换时不能载入另一组");
    click("an-close");
    await setLocal(fixture.selected);
    // 只模拟已载入版本，核对取消时保留绑定，不检查方案、不触发计算。
    for(const binding of ["控制网","改正相机"]){
      // Switching from the loaded network to the corrected cameras asks for
      // confirmation too. Accept just this setup before exercising Cancel.
      const setup=[];
      window.confirm=text=>{setup.push(text);return true;};
      const id="a".repeat(32);
      if(binding==="控制网")await window.productionUI.useNetwork(fixture.ids,{run_id:id,version:id});
      else await window.productionUI.useSolution(fixture.ids,"dem",{id});
      check(window.productionUI.pairSources().binding===binding,"未载入"+binding+" / "+setup.join(" / "));
      if(binding==="改正相机")check(setup.length===1&&setup[0].includes("解除原绑定"),"切换相机前未确认");
      click("prod-pairs");
      check($("an-source").value==="production"&&$("an-scope").textContent.includes("本次输入 2 项"),"应使用处理页的实际输入");
      await screen("production",2);
      let question="";
      window.confirm=text=>{question=text;return false;};
      $("an-list").querySelector(".an-use").click();
      await wait(()=>!$("an-close").disabled);
      check(question.includes("替换")&&question.includes(binding)&&$("analysis-dialog").open,"替换要先确认 "+binding+" / "+question+" / "+$("an-message").textContent);
      check(window.productionUI.pairSources().binding===binding,"取消要保留绑定");
      if(binding==="控制网")click("an-close");
    }
    await screen("local-selected",3);
    const local=window.productionUI.pairSources();
    check(local.selected===fixture.selected.length&&local.selectedIds.join()===fixture.selected.join(),
      "本地勾选必须核对具体影像，不能只比较景数");
    await screen("local",4);
    click("an-close");
    check(window.productionUI.pairSources().ids.join()===fixture.ids.join(),"取消后保留左右顺序");
    window.confirm=()=>true;
    $("prod-chosen").querySelector("button[aria-label^='移除']").click();
    click("prod-pairs");
    check($("an-review").disabled&&$("an-scope").textContent.includes("需要两次不同观测"),"一景不能自动扩大范围");
    await screen("local",4);
    window.confirm=()=>true;
    $("an-list").querySelector(".an-use").click();
    await wait(()=>!$("analysis-dialog").open);
    check(window.productionUI.pairSources().ids.join()===fixture.ids.slice().reverse().join(),"已确认新顺序");
    state.ok=true;
  }catch(e){state.error=e.message;state.stack=e.stack;}
  finally{window.confirm=originalConfirm;state.done=true;}
})();
