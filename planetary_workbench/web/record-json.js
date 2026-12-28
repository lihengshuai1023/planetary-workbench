"use strict";
// 纳秒时间和文件属性可能超出 Number 安全范围。保留只读记录中这些整数的原文，
// 让相邻的时间仍可区分，也不改变业务代码或导出文件中的数字类型。
window.recordJSON=(()=>{
  const fields=new WeakMap();
  const hasSource=JSON.parse("1",(_,value,context)=>context?.source)==="1";
  const unsafe=n=>Number.isInteger(n)&&!Number.isSafeInteger(n);
  // 只扫描已经过 JSON.parse 或 JSON.stringify 的文本。完整跳过字符串、转义和数值的指数部分。
  const tokens=/"[^"\\]*(?:\\.[^"\\]*)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?/g;
  function remember(record,key,source){
    if(!fields.has(record))fields.set(record,new Map());
    fields.get(record).set(key,source);
  }
  const detail=/^tasks\/[^/]+\/(?:products\/[^/]+(?:\/(?:label|camera|camera-sampling|raster))?|production\/[^/]+|downloads\/[^/]+(?:\/[^/]+)?)$/;
  function parse(text){
    if(!/\d{16}/.test(text))return JSON.parse(text);
    if(!hasSource){
      // 老引擎按键比对原记录与整数原文副本。键顺序、重复键及字符串都由原生解析器处理。
      const root=JSON.parse(text);
      const quoted=text.replace(tokens,s=>/^-?\d{16,}$/.test(s)&&unsafe(Number(s))?'"'+s+'"':s);
      if(quoted===text)return root;
      const pending=[[root,JSON.parse(quoted)]];
      while(pending.length){
        const [record,source]=pending.pop();
        for(const key of Object.keys(record)){
          const value=record[key];
          if(value&&typeof value==="object")pending.push([value,source[key]]);
          else if(unsafe(value)&&typeof source[key]==="string")remember(record,key,source[key]);
        }
      }
      return root;
    }
    return JSON.parse(text,function(key,value,context){
      if(unsafe(value)&&/^-?\d+$/.test(context?.source))remember(this,key,context.source);
      return value;
    });
  }
  function original(record,key){
    const source=fields.get(record)?.get(String(key));
    if(source!==undefined&&record[key]===Number(source))return source;
  }
  function equal(a,key,b,other){
    if(a[key]!==b[other])return false;
    return original(a,key)===original(b,other);
  }
  function stringify(record,extra){
    const root=extra?{...record,...extra}:record;
    const ordered=typeof JSON.rawJSON==="function"?null:[];
    const json=JSON.stringify(root,function(key,value){
      if(!unsafe(value))return value;
      let owner=this;
      if(this===root&&extra)owner=Object.prototype.propertyIsEnumerable.call(extra,key)?extra:record;
      const text=original(owner,key);
      if(ordered)ordered.push(text);
      else if(text!==undefined)return JSON.rawJSON(text);
      return value;
    },2);
    if(!ordered?.some(Boolean))return json;
    // 按原生序列化顺序还原裸数字。未记录的同类数字也占位，不使用可伪造的字符串标记。
    let i=0;
    const output=json.replace(tokens,s=>s[0]!=='"'&&unsafe(Number(s))?ordered[i++]??s:s);
    return i===ordered.length?output:json;
  }
  return {detail,parse,equal,stringify};
})();
