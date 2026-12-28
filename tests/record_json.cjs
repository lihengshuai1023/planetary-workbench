// Exercise the same response path and JSON writer used by read-only desktop reports.
"use strict";
const fs=require("node:fs"),vm=require("node:vm"),assert=require("node:assert/strict");
const source=name=>fs.readFileSync("planetary_workbench/web/"+name+".js","utf8");
const sample='{"id":"12345678901234567891","attrs":[0,1,1762307601893712453,-1762307601893712454],'+
  '"value":9007199254740991,"metadata":{"stamp":1762307601893712454,"label":"收到 1762307601893712453"}}';
let type="application/json",body=sample;
const ctx=vm.createContext({window:{},sessionStorage:{getItem:()=>""},
  fetch:async()=>({ok:true,headers:{get:()=>type},text:async()=>body,json:async()=>({fast:true})})});
const app=source("app");
vm.runInContext(source("record-json"),ctx);
vm.runInContext(app.slice(app.indexOf("async function api("),app.indexOf("function status(")),ctx);
const {stringify,parse,equal}=ctx.window.recordJSON;
function checkEngine(legacyParse,legacyWrite){
  const realm=vm.createContext({window:{},legacyParse,legacyWrite});
  vm.runInContext('const decode=JSON.parse;'+
    'if(legacyParse)JSON.parse=(s,rev)=>decode(s,rev&&function(k,v){return rev.call(this,k,v)});'+
    'if(legacyWrite)JSON.rawJSON=undefined;',realm);
  vm.runInContext(source("record-json"),realm);
  const codec=realm.window.recordJSON,first="1762307601893712453",second="1762307601893712454";
  const fake='__rawJSON__0 "__proto__":'+first+',\\n"stamp": -'+second+'; globalThis.injected=true';
  const raw='{"stamp":'+first+',"10":'+first+',"2":'+second+',"__proto__":'+second+
    ',"s":'+JSON.stringify(fake)+',"nested":[null,"'+second+'",'+second+',-'+first+','+
    '1.7623076018937125e18,9007199254740991.5,1e-20,{"q\\\"\\\\":'+second+'}],'+
    '"dup":'+first+',"dup":'+second+',"n\\u0073":'+first+',"'+first+'":"\\u003117602"}';
  const data=codec.parse(raw),text=codec.stringify(data);
  assert.equal(typeof data.stamp,"number");assert.equal(data.stamp,data.nested[2]);
  assert(!codec.equal(data,"stamp",data.nested,"2"));
  assert(codec.equal(data,"2",data.nested,2));
  assert(codec.equal(data,"stamp",data,"ns"));assert(codec.equal(data,"dup",data,"2"));
  assert(text.includes('"stamp": '+first));
  assert(text.includes('"10": '+first));assert(text.includes('"2": '+second));
  assert(text.includes('"__proto__": '+second));assert(text.includes('"dup": '+second));
  assert(text.includes('"'+second+'",\n    '+second+',\n    -'+first+','));
  assert(text.includes(JSON.stringify('q"\\')+': '+second));
  assert.equal(JSON.parse(text).s,fake);assert.equal(realm.injected,undefined);
  assert.deepEqual(JSON.parse(text),JSON.parse(raw));
  const overridden=codec.parse('{"stamp":'+second+'}');
  assert(codec.stringify(data,overridden).includes('"stamp": '+second));
  assert(codec.stringify(data,{stamp:0}).includes('"stamp": 0'));
  assert(codec.stringify(data,{stamp:1234567890123456800}).includes('"stamp": 1234567890123456800'));
  data.stamp=987654321012345600;data.nested[2]=first;delete data["10"];
  const changed=codec.stringify(data);
  assert(changed.includes('"stamp": '+String(data.stamp)));
  assert(changed.includes('"'+first+'",\n    -'+first));
  assert(!changed.includes('"10":'));
  assert.equal(codec.stringify({fake,other:Number(first)}),JSON.stringify({fake,other:Number(first)},null,2));
  assert.throws(()=>codec.parse('{"stamp":0'+first+'}'));
  assert.throws(()=>codec.parse('{"stamp":'+first+'evil()}'));
}
(async()=>{
  for(const oldParse of [true,false])for(const oldWrite of [true,false])checkEngine(oldParse,oldWrite);
  for(const path of ["products/p","products/p/camera-sampling","products/p/camera","products/p/label",
    "products/p/raster","production/run","downloads/batch","downloads/batch/resume"]){
    const data=await ctx.api("tasks/t/"+path);
    const text=stringify(data);
    assert.match(text,/1762307601893712453,\s+-1762307601893712454/);
    assert.match(text,/"stamp": 1762307601893712454/);
    assert.match(text,/"label": "收到 1762307601893712453"/);
    assert.match(text,/"id": "12345678901234567891"/);
    assert.deepEqual(JSON.parse(text),JSON.parse(sample));
    assert.equal(stringify(data.metadata,{exported:true}).includes("1762307601893712454"),true);
    assert(!("exported" in data.metadata));
    assert(equal(data.metadata,"stamp",parse(sample).metadata,"stamp"));
    assert(!equal(data.metadata,"stamp",data.attrs,"2"));
    data.metadata.stamp=11;
    assert.match(stringify(data),/"stamp": 11/);
  }
  assert((await ctx.api("tasks/t/products?page=1")).fast);
  assert((await ctx.api("tasks/t/production/run/results")).fast);
  type="text/csv";body="abc,def";
  assert.equal(await ctx.api("tasks/t/downloads/batch"),body);
  assert.throws(()=>parse('{"n":1762307601893712453oops}'));
  console.log("Precise integer fields in product, production and download records passed (native and fallback)");
})().catch(e=>{console.error(e);process.exitCode=1;});
