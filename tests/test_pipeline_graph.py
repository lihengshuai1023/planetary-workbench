"""Exercise the actual diagram and port definitions without needing a desktop session."""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "需 Node 运行前端逻辑")
class Graph(unittest.TestCase):
    def test_editor_handoff(self):
        subprocess.run(["node", str(Path(__file__).with_name("pipeline_handoff.cjs"))],
                       check=True, timeout=15)

    def test_reconnect_and_stages(self):
        js = """
const assert=require('node:assert/strict');
global.window={};
require('./pipeline_fields.js');
require('./pipeline_graph.js');
const {model,wires}=window.pipelineDiagramModel;
const file={name:'FROM',mode:'input',type:'cube',required:true};
const out={name:'TO',mode:'output',type:'cube',required:true};
const def={name:'crop',runnable:true,parameters:[file,out]};
const group={name:'automos',runnable:true,parameters:[{...file,multiple:true,min_items:2},out]};
const definitions=[def,def,group,def];
const s=(name,binding,output)=>({name,bindings:{FROM:binding},params:{TO:output}});
const steps=[s('crop',{kind:'each'},'a'),
             s('crop',{kind:'step',step:0,output:'a.cub'},'b.cub'),
             s('automos',{kind:'group',step:1,output:'b.cub'},'merged.cub'),
             s('crop',{kind:'step',step:2,output:'merged.cub'},'final')];
const snapshot=JSON.stringify(steps);
const result=model(steps,definitions,6);
assert.equal(result.calls,14);
assert.equal(result.per,2);
assert.equal(result.split,2);
assert.equal(result.edges.length,4);
assert.deepEqual(result.rows.flatMap(r=>r.errors),[]);
assert.equal(model(steps,definitions,0).missing,true);
assert.equal(model(steps,definitions,1).rows[2].errors[0].key,'FROM');
assert.deepEqual(wires(2,1,steps,definitions),[]);
assert.deepEqual(wires(-1,3,steps,definitions).map(w=>w.b.kind),['input']);
assert.deepEqual(wires(0,3,steps,definitions).map(w=>[w.b.kind,w.b.output,w.number]),[['group','a.cub',true]]);
assert.deepEqual(wires(1,2,steps,definitions).map(w=>w.b.kind),['group']);
assert.deepEqual(wires(2,3,steps,definitions).map(w=>w.b.kind),['step']);
assert.equal(JSON.stringify(steps),snapshot);
steps[3].bindings.FROM={kind:'step',step:0,output:'a.cub'};
assert.match(model(steps,definitions,2).rows[3].errors[0].text,/整组/);
steps[1].bindings.FROM={kind:'input',index:2};
assert.match(model(steps,definitions,2).rows[1].errors[0].text,/超出/);
steps[2].bindings.FROM={kind:'group',step:3,output:'final.cub'};
assert.match(model(steps,definitions,2).rows[2].errors[0].text,/之前/);
delete steps[0].params.TO;
assert.equal(model(steps,definitions,2).rows[0].errors[0].key,'TO');
assert.deepEqual(wires(0,1,steps,definitions),[]);
steps[0].params.TO="image.tif";
assert.deepEqual(wires(0,1,steps,definitions),[]);
const y={name:"yolo_crater",params:{},bindings:{IMAGES:{kind:"all"}}};
const m={name:"matchcrater",params:{CSV_DIR:"/external"},bindings:{DETECTIONS:{kind:"run",step:0}}};
const defs=[{runnable:true,parameters:[{...file,name:"IMAGES",multiple:true}]},
            {runnable:true,parameters:[{name:"DETECTIONS",mode:"run"}]}];
assert.equal(wires(0,1,[y,m],defs)[0].b.kind,"run");
assert.equal(model([y,m],defs,2).rows[1].errors[0].key,"CSV_DIR");
assert.equal(wires(0,1,[{...y,name:"crop"},m],defs).length,0);
// 半径模型在两景之间时，序号、汇总候选和批量估算需与服务端一致。
const spice={name:"spiceinit",params:{},bindings:{FROM:{kind:"each"},MODEL:{kind:"input",index:1}}};
const camera={name:"spiceinit",runnable:true,parameters:[file,{...file,name:"MODEL",persistent:true}]};
const stereo={name:"stereo",runnable:true,parameters:["LEFT","RIGHT"].map(name=>({...file,name}))};
const pair=window.newPipelineStep(stereo,1,[spice],[camera]);
assert.deepEqual([pair.bindings.LEFT.index,pair.bindings.RIGHT.index],[0,2]);
const plan=model([spice,pair],[camera,stereo],3);
assert.equal(plan.calls,3);
assert.deepEqual(plan.rows.flatMap(row=>row.errors),[]);
pair.bindings.RIGHT.index=1;
assert.match(model([spice,pair],[camera,stereo],3).rows[1].errors[0].text,/半径模型/);
const bundle={name:"bundle_adjust",runnable:true,parameters:[{...file,name:"IMAGES",multiple:true,min_items:2}]};
const gather=window.newPipelineStep(bundle,1,[spice],[camera]);
assert.match(model([spice,gather],[camera,bundle],2).rows[1].errors[0].text,/至少需要 2 景/);
const adjusted=window.newPipelineStep(stereo,2,[spice,gather],[camera,bundle]);
assert.equal(adjusted.bindings.RIGHT.index,2);
assert.deepEqual(wires(-1,0,[spice],[camera]).filter(w=>w.key==="MODEL").map(w=>w.b.kind),["input"]);
assert.equal(wires(0,1,[spice,spice],[camera,camera]).some(w=>w.key==="MODEL"),false);
spice.bindings.MODEL={kind:"each"};
assert.match(model([spice],[camera],3).rows[0].errors[0].text,/原始输入序号/);
"""
        subprocess.run(["node", "-e", js], check=True, timeout=15,
                       cwd=Path(__file__).resolve().parents[1] / "planetary_workbench/web")

