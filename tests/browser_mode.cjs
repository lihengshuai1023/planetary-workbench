// Browser tabs share the launcher but never the lifetime of a page.
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const source=fs.readFileSync("planetary_workbench/web/browser.js","utf8");

test("同一浏览器复制页面与后退恢复具有独立生命周期",()=>{
  let counter=0;
  const crypto={getRandomValues(buffer){return buffer.fill(++counter);}};
  function load(){
    const events={},calls=[];
    const handlers={addEventListener(name,listener){events[name]=listener;}};
    const ctx={crypto,window:handlers,document:{...handlers,hidden:false},
      setInterval(handler){events.tick=handler;},
      sessionStorage:{getItem:()=>"context"},
      fetch:async (url,opts)=>{
        calls.push([url,opts,JSON.parse(opts.body)]);
      }};
    vm.runInNewContext(source,ctx);
    events.pageshow({persisted:false});
    function last(){
      const [url,opts,row]=calls.at(-1);
      assert.equal(url,"/api/browser");
      assert.equal(opts.method,"POST");assert.ok(opts.keepalive);
      assert.equal(opts.headers.Authorization,"Bearer context");
      assert.match(row.page,/^[0-9a-f]{32}$/);
      return row;
    }
    return {calls,events,last};
  }
  const a=load(),b=load(),first=a.last();
  assert.equal(first.state,"open");assert.notEqual(first.page,b.last().page);
  a.events.tick();assert.deepEqual(a.last(),first);
  a.events.pagehide({persisted:true});
  assert.deepEqual(a.last(),{...first,state:"closing"});
  const count=a.calls.length;
  a.events.tick();a.events.visibilitychange();assert.equal(a.calls.length,count);
  a.events.pageshow({persisted:true});
  assert.equal(a.last().state,"open");assert.notEqual(a.last().page,first.page);
  assert.equal(b.last().state,"open");
});
