(async()=>{
  const state=window.archiveTest={},f=window.archiveFixture,d=k=>$("dt-"+k);
  function check(ok,text){
    if(!ok)throw Error(text+" · "+d("message").textContent+" · "+d("checks").textContent);
  }
  async function until(done,text){
    for(let i=0;i<120;i++){
      if(done())return;
      await new Promise(r=>setTimeout(r,65));
    }
    check(false,text);
  }
  async function examine(){
    d("check").click();
    await until(()=>!d("start").disabled||d("message").classList.contains("error"),"未返回检查结果");
  }
  function choices(){
    return [...d("fields").querySelectorAll(".dt-list input")];
  }
  try{
    await openTask(f.task);
    await window.productionUI.showRun(f.first);
    await until(()=>$("df-join")&&!$("df-join").disabled,"没有跨组入口");
    $("df-join").click();
    await until(()=>d("dialog").open,"没有打开跨组正射选择");
    let rows=choices();
    check(rows.length===2&&rows[0].checked&&!rows[1].checked,"默认应该只选择原组");
    check(rows[0].value==="ortho-1"&&rows[1].value===f.second+":ortho-1","两组的同名步骤混淆");
    rows[1].click();
    await examine();
    check(!d("start").disabled&&d("checks").textContent.includes("合用 2 组最终正射"),"未能准备跨组方案");
    rows[0].click();
    check(d("start").disabled,"选择改变后应重新检查");
    await examine();
    check(d("start").disabled&&d("message").textContent.includes("至少保留"),"仅保留追加组时应要求切换原组");
    d("close").click();

    await window.productionUI.showRun(f.output);
    $("df-open").click();
    await until(()=>d("dialog").open,"未能重新打开跨组结果");
    rows=choices();
    check(rows.length===2&&rows.every(i=>i.checked),"重开丢失原勾选");
    check(d("blend").value==="best","重开丢失融合方式");
    check(d("fields").querySelector(".df-manual ol")?.textContent.includes("test2"),"第二组的接缝规则丢失");
    rows[1].click();
    await examine();
    check(d("start").disabled&&d("message").textContent.includes("接缝规则"),"不能静默丢弃规则");
    rows[1].click();
    await examine();
    check(!d("start").disabled&&d("checks").textContent.includes("局部锁定"),"恢复第二组后无法检查原规则");
    d("close").click();
    state.ok=true;
  }catch(e){state.error=String(e);}
  state.done=true;
})();
