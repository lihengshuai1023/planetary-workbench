"use strict";
// A single parse error in e.g. transfers.js used to break opening every task,
// including tasks without a download. Parse the exact classic script set as loaded.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const base = path.resolve(__dirname,"../planetary_workbench/web");
const html = fs.readFileSync(path.join(base,"index.html"),"utf8");
const files = [...html.matchAll(/<script\b[^>]*\bsrc=["']\/([^"'?]+)(?:\?[^"']*)?["']/gi)].map(m=>m[1]);
assert(files.includes("app.js") && files.includes("transfers.js"));
assert.equal(new Set(files).size,files.length,"桌面脚本重复加载");
const own = [];
for(const file of files){
    const src = fs.readFileSync(path.join(base,file),"utf8");
    new vm.Script(src,{filename:file});
    if(!file.includes("/"))own.push(src+"\n");
}
// Duplicate top-level lexical bindings across deferred classic scripts are fatal too.
new vm.Script(own.join("\n;\n"),{filename:"workbench-classic-scripts.js"});
console.log("已检查桌面脚本",files.length);
