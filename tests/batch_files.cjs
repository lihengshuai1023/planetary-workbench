// Offline interaction checks. No product pages, remote checks or downloads are requested.
const assert=require('node:assert/strict'),test=require('node:test'),vm=require('node:vm'),fs=require('node:fs');

function node(tag,textContent=''){
  return {tag,textContent,children:[],dataset:{},value:'',checked:false,disabled:false,
    classList:{toggle(){},add(){}},setAttribute(k,v){this[k]=v;},focus(){},
    append(...items){this.children.push(...items);},replaceChildren(...items){this.children=items;},
    addEventListener(k,f){this['on'+k]=f;},showModal(){this.open=true;},
    close(){this.open=false;this.onclose?.();},closest(){return this;},
    get valueAsNumber(){return this.value===''?NaN:Number(this.value);},
    get selectedOptions(){return this.options.filter(o=>o.value===this.value);},
    querySelector(){return this.options.find(o=>o.value==='map_projected');},
    click(){if(!this.disabled)return this.onclick?.();}};
}
const file=id=>({id,filename:id+'.cub',bytes:10,role:'raw'});
const cart=(revision,...ids)=>({revision,file_count:ids.length,files:ids.map(file),
  groups:ids.length?{scene:{catalog_id:'catalog',file_ids:ids}}:{}});
function fixture(n=4){
  const elements=new Map(),$=id=>{if(!elements.has(id))elements.set(id,node(id));return elements.get(id);};
  const inputs=id=>$(id).children.map(row=>row.children[0].children[0]);
  const ids=Array.from({length:n},(_,i)=>'scene:'+String(i+1).padStart(4,'0'));
  const calls=[],state={cart:cart(0),catalog:{id:'catalog',product_id:'scene',files:[file('a'),file('b')]},
    history:[],snapshot:{selection_sha256:'snapshot',ids,batch_size:2},drafts:[],questions:[]};
  const api=(path,method,body)=>{
    calls.push({path,method,body});
    if(path==='/download-cart'&&!method)return state.cart;
    if(path==='/files')return structuredClone(state.catalog);
    if(path==='/manifests'&&!method)return state.history;
    if(path==='/batch-files'&&!method)return state.snapshot;
    return state.respond(path,method,body);
  };
  const ctx=vm.createContext({$,node,api,current:{id:'task'},onlineSession:'session',onlineBase:()=>'',
    onlineBusy:false,onlinePage:{selected_count:n,criteria:{source:'shadowcam'},outside_selection:[ids[n-1]]},
    status(){},fail(e){throw e;},confirm(q){state.questions.push(q);return !state.cancel;},
    window:{},downloadSizeSummary:()=>'10 B',selectionSizeSummary:()=>'10 B',downloadSizeCell:()=>node('td'),
    renderManifestStatus(){},manifestReady(){state.drafts=[];},manifestDifference:()=>true,
    document:{createDocumentFragment:()=>node('fragment'),querySelectorAll(q){
      if(q==='#location-results select')return state.drafts;
      const match=q.match(/^#(file-options|download-cart-files) input(:checked)?$/);
      return match?inputs(match[1]).filter(b=>!match[2]||b.checked):[];
    }},state});
  $('batch-kind').options=['raw','calibrated','map_projected'].map(value=>({value,textContent:value}));
  $('batch-kind').value='raw';$('batch-labels').checked=$('file-labels').checked=true;
  const run=code=>vm.runInContext(code,ctx);
  for(const file of ['files','batch'])run(fs.readFileSync('planetary_workbench/web/'+file+'.js','utf8'));
  run('renderDownloadCart(state.cart)');
  const open=()=>run('openFileCatalog({id:"scene"})');
  const submit=(save=false)=>$('batch-form').onsubmit({preventDefault(){},submitter:$(save?'batch-save':'batch-start')});
  return {$,inputs,state,calls,run,open,submit};
}

test('检查远端大小后按文件身份保留勾选，清空或换任务后不复用',async()=>{
  const {$,state,inputs,run}=fixture();
  state.cart=cart(1,'a','b');run('renderDownloadCart(state.cart)');
  inputs('download-cart-files')[0].checked=true;
  state.respond=()=>cart(2,'b','a');
  await $('download-check').click();
  assert.deepEqual(inputs('download-cart-files').map(b=>b.checked),[false,true]);
  assert.equal($('download-select-all').indeterminate,true);
  state.respond=()=>cart(3);
  await $('download-clear').click();run('renderDownloadCart(state.cart)');
  assert.equal(inputs('download-cart-files')[0].checked,false);
  inputs('download-cart-files')[1].checked=true;
  run('clearDownloads();renderDownloadCart(state.cart)');
  assert.equal(inputs('download-cart-files')[1].checked,false);
});

test('关闭后立即重开同景，先前的延迟 close 不应中断新对话框',async()=>{
  const {$,open,inputs}=fixture();
  await open();$('file-dialog').open=false;
  const next=open();$('file-dialog').onclose();await next;
  assert.equal(inputs('file-options').length,2);
});

test('单景更新中切换任务，迟来的结果不得锁住新任务',async()=>{
  const {$,open,state,inputs,run}=fixture();
  await open();inputs('file-options')[0].checked=true;
  let resolve;state.respond=()=>new Promise(r=>resolve=r);
  const old=$('file-apply').click();assert.equal($('file-options').inert,true);
  run('clearDownloads();current.id="next";renderDownloadCart(state.cart)');
  assert.equal($('file-dialog').open,false);
  await open();resolve(cart(1,'a'));await old;
  assert.equal($('file-close').disabled,false);assert.equal($('file-options').inert,false);
  assert.equal(run('downloadCart.file_count'),0);
});

test('单景编辑期间待选刷新，不得用新版号覆盖未展示的选择',async()=>{
  const {$,open,state,inputs,run,calls}=fixture();
  await open();inputs('file-options')[0].checked=true;
  state.cart=cart(1,'b');await run('loadDownloadPreparation()');
  await $('file-apply').click();
  assert.equal(calls.some(c=>c.method==='PUT'),false);
  assert.match($('file-status').textContent,/重新打开/);
});

test('原来源页中已选文件缺失，不可通过更新同景静默移除',async()=>{
  const {$,open,state,inputs}=fixture();
  state.cart=cart(1,'a','missing');await open();
  assert.equal(inputs('file-options')[0].checked,true);
  assert.equal($('file-save').disabled,true);assert.equal($('file-apply').disabled,true);
  assert.match($('file-status').textContent,/未列出/);
});

test('本地待确认关联在取消单景、批量保存和查看分批时保留',async()=>{
  const {$,open,inputs,state,calls,run,submit}=fixture();
  state.drafts=[{value:'pending'}];state.cancel=true;
  await open();inputs('file-options')[0].checked=true;$('file-options').onchange();
  await $('file-save').click();
  assert.equal(calls.some(c=>c.method==='PUT'),false);$('file-dialog').close();
  await $('batch-open').click();await submit(true);await $('batch-split').click();
  run('receiptButton(batchPlan,{id:"old",number:1})');
  await $('batch-receipts').children[0].click();
  assert.equal(state.questions.length,4);assert.equal(state.drafts.length,1);
  assert.equal(calls.some(c=>c.path.startsWith('/manifest')||c.path.startsWith('/batch')&&c.method==='POST'),false);
});

test('跨页大批、筛选外标记和手动停止后继续',async()=>{
  const {$,state,submit}=fixture(1100);
  await $('batch-open').click();
  assert.match($('batch-count').textContent,/筛选外 1 景/);
  assert.equal($('batch-last').valueAsNumber,500);
  $('batch-first').value=1097;$('batch-first').oninput();
  assert.equal($('batch-last').valueAsNumber,1100);
  assert.match($('batch-results').children[0].children.at(-1).children[1].textContent,/筛选外/);
  state.respond=(path,method,body)=>{
    assert.equal(body.offset,1096);assert.equal(body.count,2);
    $('batch-stop').click();
    state.cart=cart(1,'a','b');
    return {revision:1,results:state.snapshot.ids.slice(1096,1098).map(id=>({id,added:1}))};
  };
  await submit(true);
  assert.match($('batch-status').textContent,/1099/);
  assert.equal($('batch-continue').hidden,false);
  $('batch-continue').click();
  assert.equal($('batch-first').valueAsNumber,1099);
});

test('普通范围变化不清空独立拆批回执，修改拆批条件则清空',async()=>{
  const {$,run}=fixture();
  await $('batch-open').click();
  run('receiptButton(batchPlan,{id:"part",number:1})');
  $('batch-first').value=2;$('batch-first').oninput();
  assert.equal($('batch-receipts').children.length,1);
  $('batch-kind').value='calibrated';$('batch-kind').oninput();
  assert.equal($('batch-receipts').children.length,0);
});

test('批量执行切任务，旧回包不能阻塞或解锁新操作',async()=>{
  const {$,state,run,submit}=fixture();
  await $('batch-open').click();
  let resolve;state.respond=()=>new Promise(r=>resolve=r);
  const old=submit();const finish=resolve;
  run('clearDownloads();current.id="next";renderDownloadCart(state.cart)');
  assert.equal($('batch-dialog').open,false);
  await $('batch-open').click();const fresh=submit();
  finish({revision:1,results:[]});await old;
  assert.equal(run('batchRunning'),true);assert.equal($('batch-close').disabled,true);
  resolve({revision:0,results:[]});await fresh;
  assert.equal(run('batchRunning'),false);
});

test('单景合并后另存失败可重试，核对写入后的新版号',async()=>{
  const {$,state,inputs,open}=fixture();
  await open();inputs('file-options')[0].checked=true;$('file-options').onchange();
  const versions=[];
  state.respond=(path,method,body)=>{
    if(method==='PUT'){
      versions.push(body.expected_revision);
      return state.cart=cart(versions.length,'a');
    }
    if(versions.length===1)throw Error('保存失败');
    return {...state.cart,id:'saved',task_id:'task',search_id:'session'};
  };
  await $('file-save').click();assert.match($('file-status').textContent,/保存失败/);
  await $('file-save').click();
  assert.deepEqual(versions,[0,1]);
  assert.equal($('file-dialog').open,false);
});

test('单景迟到大小不回填另一窗口的列表，也不覆盖保存失败提示',async()=>{
  const {$,inputs,state,run,open}=fixture(1),heads=[];
  state.sizes=[];
  run('window.onlineSizeUpdated=(id,files)=>state.sizes.push(files[0].bytes)');
  state.catalog.files=[{...file('a'),bytes:null}];
  state.respond=(path,method)=>{
    if(path==='/file-sizes')return new Promise(resolve=>heads.push(resolve));
    if(method==='PUT')return state.cart=cart(1,'a');
    if(path==='/manifests')throw Error('保存失败');
  };
  await open();$('file-dialog').close();await open();
  const complete=async(index,bytes)=>{heads[index]({files:[{id:'a',bytes}]});await new Promise(setImmediate)};
  await complete(1,222);await complete(0,111);
  assert.deepEqual(state.sizes,[222]);
  $('file-dialog').close();await open();
  inputs('file-options')[0].checked=true;$('file-options').onchange();
  await $('file-save').click();await complete(2,333);
  assert.equal(run('downloadCatalog.files[0].bytes'),333);
  assert.equal($('file-status').textContent,'保存失败');
  assert(inputs('file-options')[0].checked&&!$('file-save').disabled);
  inputs('file-options')[0].checked=false;$('file-options').onchange();
  assert.doesNotMatch($('file-status').textContent,/保存失败/);
});

test('单景最终回执换了文件或版本，不得另存其他窗口的待选',async()=>{
  for(const response of [cart(2,'a'),cart(1,'b')]){
    const {$,state,inputs,open,calls,run}=fixture();
    await open();inputs('file-options')[0].checked=true;$('file-options').onchange();
    state.respond=()=>response;
    await $('file-save').click();
    assert($('file-dialog').open&&inputs('file-options')[0].checked);
    assert.match($('file-status').textContent,/回执与本次选择不符/);
    assert.equal(calls.some(c=>c.path==='/manifests'),false);
    assert.equal(run('downloadCart.revision'),0);
  }
});

test('双源检索按跨页实际勾选开放投影文件，混入 NAC 后收回',async()=>{
  const {$,state,run}=fixture(2);
  run('onlinePage.criteria.source="combined"');
  state.snapshot.shadowcam_only=true;
  await $('batch-open').click();
  const map=$('batch-kind').querySelector();
  assert(!map.disabled);
  $('batch-kind').value=map.value;
  $('batch-dialog').close();state.snapshot.shadowcam_only=false;await $('batch-open').click();
  assert(map.disabled);assert.equal($('batch-kind').value,'raw');
});

test('批量最终保存核对勾选快照，冲突后保留待选，关闭重开才能重试',async()=>{
  const {$,state,run,submit,calls}=fixture(2);
  run('function loadOnlinePage(){onlinePage.selection_key="changed"}');
  await $('batch-open').click();
  state.respond=(path,method,body)=>{
    if(path==='/manifests')throw Object.assign(Error("勾选已变化，未保存清单。"),{status:409});
    state.cart=cart(1,'a');
    return {revision:1,results:state.snapshot.ids.map((id,index)=>({id,added:index}))};
  };
  await submit(true);
  const saves=calls.filter(c=>c.path==='/manifests');
  assert.equal(saves.length,1);
  assert.equal(saves[0].body.selection_sha256,state.snapshot.selection_sha256);
  assert.equal(run("onlinePage.selection_key"),"changed");
  assert.equal(run('downloadCart.file_count'),1);
  assert($('batch-dialog').open&&$('batch-start').disabled&&$('batch-save').disabled);
  assert.match($('batch-status').textContent,/未保存清单/);
  await submit(true);
  assert.equal(calls.filter(c=>c.path==='/manifests').length,1);
  state.snapshot.selection_key="changed";
  $('batch-dialog').close();await $('batch-open').click();
  assert(!$('batch-save').disabled);
});

test('拆批时换景，统一刷新并停用原范围。暂时占用不清空拆批参数',async()=>{
  for(const changed of [false,true]){
    const {$,state,run}=fixture(3);
    run('function loadOnlinePage(){onlinePage.selection_key="refreshed"}');
    await $('batch-open').click();
    $('batch-pack').value=2;$('batch-pack').oninput();
    state.respond=()=>{
      if(changed)state.snapshot={...state.snapshot,selection_sha256:'changed'};
      throw Object.assign(Error(changed?'勾选已变化':'正在准备其他文件清单'),{status:409});
    };
    await $('batch-split').click();
    assert.equal($('batch-pack').valueAsNumber,2);
    for(const name of ['split','start','save'])assert.equal($('batch-'+name).disabled,changed);
    assert.equal(run('onlinePage.selection_key'),changed?'refreshed':undefined);
  }
});

test('在普通单份范围无效时拆批保存，完成后保持普通提交禁用',async()=>{
  const {$,state}=fixture();
  await $('batch-open').click();
  $('batch-last').value=0;$('batch-last').oninput();
  assert.equal($('batch-save').disabled,true);
  state.respond=()=>({total:4,position:4,receipts:[]});
  await $('batch-split').click();
  assert.equal($('batch-start').disabled,true);
  $('batch-last').value=2;$('batch-last').oninput();
  assert.equal($('batch-start').disabled,false);
});

test('单景无分批入口，清单已不存在时显示错误',async()=>{
  const {$,run}=fixture(1);
  await $('batch-open').click();
  assert.equal($('batch-series').hidden,true);
  await assert.rejects(run('loadDownloadPreparation("gone")'),/指定清单不存在/);
});

test('较早的待选读取迟到，不应将已更新的清单回退',async()=>{
  const {$,state,inputs,run,open}=fixture();
  let resolve;state.history=new Promise(r=>resolve=r);
  const old=run('loadDownloadPreparation()');
  await open();inputs('file-options')[0].checked=true;
  state.respond=()=>cart(1,'a');await $('file-apply').click();resolve([]);await old;
  assert.equal(run('downloadCart.revision'),1);
  assert.equal(inputs('download-cart-files')[0].value,'a');
});

test('批量另存失败后不能按已经保存跳到下一批',async()=>{
  const {$,state,submit}=fixture();
  await $('batch-open').click();
  $('batch-last').value=2;$('batch-last').oninput();
  state.respond=path=>{
    if(path==='/manifests')throw Error('写入失败');
    state.cart=cart(1,'a','b');
    return {revision:1,results:state.snapshot.ids.slice(0,2).map(id=>({id,added:1}))};
  };
  await submit(true);
  assert.match($('batch-status').textContent,/写入失败/);
  assert.equal($('batch-continue').hidden,true);
});

test('旧 NAC 定标号在筛选外时，按同一景标记并保留原提交编号',async()=>{
  const {$,state,run}=fixture(1);
  const raw='nac:M117027072RE',old='nac:M117027072RC';
  run('onlinePage.selection_key="key";onlinePage.outside_selection=["nac:M117027072RE"]');
  Object.assign(state.snapshot,{selection_key:'key',ids:[old],selection_aliases:{[old]:raw}});
  await $('batch-open').click();
  assert.equal($('batch-count').hidden,false);
  assert.match($('batch-count').textContent,/筛选外 1 景/);
  assert.equal(run('batchPlan.ids[0]'),old);
  assert.match($('batch-results').children[0].children[0].children[1].textContent,/筛选外/);
});

test('跨窗口同数换景，刷新并停在核对提示，不按新列表直接保存',async()=>{
  const {$,state,run,submit,calls}=fixture(3);
  state.snapshot.selection_key='new';
  run('onlinePage.selection_key="old";function loadOnlinePage(){onlinePage.selection_key="new";}');
  await $('batch-open').click();
  assert.equal(run('onlinePage.selection_key'),'new');
  assert.equal($('batch-save').disabled,true);assert.match($('batch-status').textContent,/勾选已变化/);
  await submit(true);assert.equal(calls.some(c=>c.method==='POST'),false);
  $('batch-dialog').close();await $('batch-open').click();
  assert.equal($('batch-save').disabled,false);
});

test('手动设置一小段后暂停，续选上限不能扩大到后面的其他影像',async()=>{
  const {$,state,submit}=fixture(50);
  await $('batch-open').click();
  $('batch-first').value=10;$('batch-first').oninput();
  $('batch-last').value=15;$('batch-last').oninput();
  state.respond=()=>{
    $('batch-stop').click();state.cart=cart(1,'a','b');
    return {revision:1,results:state.snapshot.ids.slice(9,11).map(id=>({id,added:1}))};
  };
  await submit();$('batch-dialog').close();await $('batch-open').click();$('batch-continue').click();
  assert.equal($('batch-first').valueAsNumber,12);
  assert.equal($('batch-last').valueAsNumber,15);
});

// 另一份客户端在最后一次读取待选后、写入清单前删掉 XML 或清空所有待选。
for(const mode of ["remove","clear","failure","switch"]){
  test("保存冲突后刷新实际待选，不能继续用旧回执 "+mode,async()=>{
    const {$,state,run,submit,inputs}=fixture(1);
    run('function loadOnlinePage(){}');
    await $('batch-open').click();
    state.respond=path=>{
      if(path==='/manifests'){
        if(mode==='failure')Object.defineProperty(state,"cart",{get(){throw Error('断网');},configurable:true});
        else if(mode==='switch')Object.defineProperty(state,"cart",{get(){
          run('clearDownloads();current.id="other";renderDownloadCart({revision:0,groups:{},file_count:0,files:[]})');
          return cart(2,'a');},configurable:true});
        else state.cart=mode==='clear'?cart(2):cart(2,'a');
        throw Object.assign(Error("文件选择已变化，请刷新并核对后生成清单"),{status:409});
      }
      state.cart=cart(1,'a','b');
      return {revision:1,results:[{id:state.snapshot.ids[0],added:2}]};
    };
    await submit(true);
    if(mode==='switch'){
      assert.equal(run("current.id"),"other");assert.equal(run('downloadCart.revision'),0);
      assert(!$('batch-dialog').open);return;
    }
    assert($('batch-save').disabled&&$('batch-start').disabled);
    assert.equal($('batch-view').hidden,mode!=='remove');
    assert.equal(inputs('download-cart-files').length,mode==='remove'?1:0);
    assert.equal($('batch-results').children.length,0);
    assert.match($('batch-status').textContent,/未保存清单/);
    if(mode!=="failure")assert.equal(run("downloadCart.revision"),2);
    else{
      assert($('download-save').disabled);assert(!$('download-refresh').disabled);
      assert.match($('download-cart-status').textContent,/刷新/);
      Object.defineProperty(state,"cart",{value:cart(2,'a'),writable:true});
      $('batch-dialog').close();await $('batch-open').click();
      assert.equal(run('downloadCart.revision'),2);assert(!$('batch-save').disabled);
    }
  });
}
test("单景冲突后刷新待选，旧表不能写到新版本",async()=>{
  const {$,state,inputs,run,open,calls}=fixture();
  await open();inputs("file-options")[0].checked=true;
  state.respond=()=>{state.cart=cart(1,'b');throw Object.assign(Error("文件选择已变化"),{status:409});};
  await $('file-apply').click();
  assert.equal(run("downloadCart.revision"),1);
  assert.equal(inputs("download-cart-files")[0].value,'b');
  assert.match($('file-status').textContent,/重新打开/);
  assert($('file-apply').disabled&&$('file-save').disabled);
  await $('file-apply').click();
  assert.equal(calls.filter(c=>c.method==='PUT').length,1);
});
