"use strict";
// Scope one repair to the observed component. A proposal is never an observed edge.
window.controlRoutes=(graph,request)=>{
  const {edge,scene}=request,isolated=scene?.degree===0;
  const pivot=scene?.index??edge.left;
  const title=isolated?"连接孤立景 "+(pivot+1):scene?"绕过中转景 "+(pivot+1):
    edge.sole_track!=null?"绕过地物 "+edge.sole_track:"绕过连接 "+(edge.left+1)+" – "+(edge.right+1);
  const members=graph.components.find(c=>c.includes(pivot));
  const vertices=members.filter(i=>i!==scene?.index);
  const parent=new Map(vertices.map(i=>[i,i]));
  function root(i){
    while(parent.get(i)!==i)i=parent.get(i);
    return i;
  }
  for(const e of graph.links){
    if(!parent.has(e.left)||!parent.has(e.right))continue;
    if(edge&&(edge.sole_track!=null?e.sole_track===edge.sole_track:
      e.left===edge.left&&e.right===edge.right))continue;
    parent.set(root(e.left),root(e.right));
  }
  const parts=new Map(vertices.map(i=>[i,root(i)]));
  const count=new Set(parts.values()).size;
  const matches=({left:a,right:b})=>isolated?a===pivot||b===pivot:
    parts.has(a)&&parts.has(b)&&parts.get(a)!==parts.get(b);
  // Count the remaining pieces after selected direct bypasses only, with the risk removed.
  function preview(chosen){
    const rows=Array.from(chosen).filter(matches);
    if(isolated)return {selected:rows.length,isolated:true};
    const merged=new Map(parts);
    for(const {left,right} of rows){
      const a=merged.get(left),b=merged.get(right);
      if(a!==b)for(const [i,v] of merged)if(v===b)merged.set(i,a);
    }
    return {selected:rows.length,before:count,after:new Set(merged.values()).size};
  }
  return {title,matches,preview};
};
