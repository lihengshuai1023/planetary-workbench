// Compare actual frame selection against exhaustive valid rectangles.
"use strict";
const assert=require("node:assert/strict");
global.window={};
require("../planetary_workbench/web/result_sources.js");
const {rectangle,supportIn,contained}=window.resultSources;
const s={grid:{width:20,height:30}};
for(const side of [65,129,257]){
  const mid=(side-1)/2,codes=new Uint8Array(side*side).fill(7);
  const data={side,codes,row:2,column:4};
  assert.deepEqual(rectangle(s,data,[side-1,side-1],[0,0]),{chip:[mid-4,mid-2,20,30],win:[0,0,20,30]});
  assert.equal(rectangle(s,data,[0,0],[mid-5,mid-3]),null);
  assert.deepEqual(rectangle(s,data,[mid,mid],[mid,mid]).win,[4,2,1,1]);
  assert.deepEqual(contained(data,[0,0,side,side]),[[0,0],[side-1,side-1]]);
  const rect=[mid-7,mid-7,15,15];
  for(const [y,n] of [0,0,0,1,1,2,2,2,3,3,4,4,5,5,6].entries()){
    for(let x=0;x<n;x++)codes[(mid-7+y)*side+(mid-7+x)]=5;
  }
  assert.deepEqual(supportIn(data,rect),{primary:225,alternate:187,displayed:225,loss:38});
  assert.deepEqual(contained(data,rect),[[mid-2,mid-7],[mid+7,mid+6]]);
}
assert.deepEqual(supportIn({codes:Uint8Array.from([0,1,2,3,4,5,6,7]),side:4},[0,0,4,2]),
                 {primary:4,alternate:4,displayed:4,loss:2});
for(let mask=0;mask<512;mask++){
  const codes=Uint8Array.from({length:9},(_,i)=>mask>>i&1?2:0);
  const data={side:3,codes};
  for(let x=0;x<3;x++)for(let y=0;y<3;y++)for(let r=x;r<3;r++)for(let b=y;b<3;b++){
    const rect=[x,y,r-x+1,b-y+1],anchor=x<=1&&y<=1&&r>=1&&b>=1;
    const valid=(l,t,h,k)=>{
      if(anchor&&(l>1||t>1||h<1||k<1))return 0;
      for(let j=t;j<=k;j++)for(let i=l;i<=h;i++)if(!codes[j*3+i])return 0;
      return (h-l+1)*(k-t+1);
    };
    let best=0;
    for(let l=x;l<=r;l++)for(let t=y;t<=b;t++)for(let h=l;h<=r;h++)for(let k=t;k<=b;k++){
      best=Math.max(best,valid(l,t,h,k));
    }
    const box=contained(data,rect);
    if(!best){assert.equal(box,null);continue;}
    const [[l,t],[h,k]]=box;
    assert.ok(l>=x&&t>=y&&h<=r&&k<=b);
    assert.equal(valid(l,t,h,k),best);
  }
}
