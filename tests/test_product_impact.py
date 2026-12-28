"""Small in-memory run graphs for the adoption preview. No production processes."""
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from planetary_workbench import production
from planetary_workbench.auditstate import fingerprint
from planetary_workbench.workflow_product import _affected


def evidence(stereo="a",risks="b"):
    return [dict(role=k,step="merged",sha256=d*64) for k,d in (("stereo",stereo),("risks",risks))]


def product(run,*parents,sources=()):
    return dict(run,mode="terrain_fusion",sources=list(sources),
                previous=[dict(id=p["id"],kind=kind) for kind,p in parents])


class Impact(unittest.TestCase):
    def setUp(self):
        self.files={}
        self.folders=[]
        self.root=Path("virtual")/"task"
        folder=SimpleNamespace(iterdir=lambda:iter(self.folders))
        self.jobs=SimpleNamespace(_task_folder=lambda _:folder)
        self.enterContext(patch.object(production,"document",side_effect=self.files.__getitem__))
        self.enterContext(patch.object(Path,"is_symlink",return_value=False))

    def run_record(self,mode,*parents,surface=None,merged=None,**extra):
        rid=f"{len(self.folders)+1:032x}"
        folder=self.root/rid
        self.folders.append(folder)
        opts=dict(mode=mode)
        if surface:
            opts["surface"]=surface
        steps=[] if merged is None else [dict(id="merged",kind="dem",files=merged)]
        snap=dict(options=opts,revision=1,task_id="task",steps=steps,**extra)
        if parents:
            snap.update(upstream=parents[0],additional_parents=list(parents[1:]))
        link=dict(id=rid,hash=fingerprint(snap),revision=1)
        self.files[folder/"snapshot.json"]=snap
        self.files[folder/"state.json"]=dict(link,task_id="task",count=len(steps),completed=steps,status="succeeded")
        return link

    def affected(self,old,new):
        hits=_affected(self.jobs,"task",old,new)
        ids=[x["id"] for x in hits]
        self.assertEqual(ids,sorted(set(ids)))
        return {x["id"]:x.get("indirect") for x in hits}

    def test_pure_height_edits_do_not_affect_stereo_orthos_or_their_doms(self):
        original=self.run_record("terrain_fusion")
        middle=self.run_record("terrain_fusion")
        terrain=self.run_record("terrain_fusion")
        pure=self.run_record("final_ortho",original,surface="stereo")
        pure2=self.run_record("final_ortho",middle,surface="stereo")
        self.run_record("dom_fusion",pure,pure2)
        final=self.run_record("final_ortho",original,surface="product")
        dom=self.run_record("dom_fusion",final)
        legacy=self.run_record("final_ortho",middle)
        new=product(terrain,("rework",middle),("rework",original))
        expected={r["id"]:None for r in (final,dom,legacy)}
        self.assertEqual(self.affected(None,new),expected)
        # The changed terrain can also be an ancestor of the adopted product.
        upper=self.run_record("final_ortho",terrain,surface="product")
        self.assertEqual(self.affected(None,dict(upper,mode="final_ortho",sources=[new])),expected)

    def test_undo_and_sibling_edits_preserve_stereo(self):
        base=self.run_record("terrain_fusion")
        edited=self.run_record("terrain_fusion")
        other=self.run_record("terrain_fusion")
        self.run_record("final_ortho",edited,surface="stereo")
        final=self.run_record("final_ortho",edited,surface="product")
        old=product(edited,("rework",base))
        for new in (product(base),product(other,("rework",base))):
            self.assertEqual(self.affected(old,new),{final["id"]:None})

    def test_rematch_breaks_equivalence_even_if_a_later_edit_did_not(self):
        base=self.run_record("terrain_fusion")
        prior=self.run_record("terrain_fusion")
        rematched=self.run_record("terrain_fusion")
        edited=self.run_record("terrain_fusion")
        first=self.run_record("final_ortho",base,surface="stereo")
        second=self.run_record("final_ortho",prior,surface="stereo")
        self.run_record("final_ortho",rematched,surface="stereo")
        dom=self.run_record("dom_fusion",first,second)
        new=product(edited,("rework",rematched),("rematch",prior),("rework",base))
        self.assertEqual(self.affected(None,new),{r["id"]:None for r in (first,second,dom)})

    def test_identical_stereo_and_risk_digests_can_clear_a_rematch_warning(self):
        base=self.run_record("terrain_fusion")
        current=self.run_record("terrain_fusion",merged=evidence())
        self.run_record("final_ortho",dict(base,files=evidence()),surface="stereo")
        changed=[]
        for files in (evidence("f"),evidence(risks="f"),evidence()[:1],evidence()*2,[],None,[None]):
            changed.append(self.run_record("final_ortho",dict(base,files=files),surface="stereo"))
        changed.append(self.run_record("final_ortho",dict(base,files=evidence()),surface="product"))
        new=product(current,("rematch",base))
        self.assertEqual(self.affected(None,new),{r["id"]:None for r in changed})

    def test_conflicting_frozen_evidence_takes_priority_over_rework_history(self):
        base=self.run_record("terrain_fusion")
        current=self.run_record("terrain_fusion",merged=evidence())
        ortho=self.run_record("final_ortho",dict(base,files=evidence(risks="c")),surface="stereo")
        self.assertEqual(self.affected(None,product(current,("rework",base))),{ortho["id"]:None})

    def test_calibration_is_indirect_and_a_parallel_direct_reference_has_priority(self):
        base=self.run_record("terrain_fusion")
        current=self.run_record("terrain_fusion")
        other=self.run_record("terrain_fusion")
        check=self.run_record("height_check",base)
        local=self.run_record("terrain_fusion",weight_source=dict(source=base))
        tuned=self.run_record("terrain_fusion",weight_source=dict(source=other,tune=dict(source=check)))
        ortho=self.run_record("final_ortho",tuned,surface="stereo")
        merged=self.run_record("dom_fusion",ortho)
        direct=self.run_record("final_ortho",base,surface="product")
        both=self.run_record("dom_fusion",ortho,direct)
        self.run_record("terrain_fusion",weight_source=dict(source=other))
        impact=self.affected(product(base),product(current))
        self.assertEqual(impact,{**{r["id"]:"calibration" for r in (local,tuned,ortho,merged)},
                                 **{r["id"]:None for r in (check,direct,both)}})

    def test_unknown_history_does_not_prove_an_unchanged_surface(self):
        base=self.run_record("terrain_fusion")
        current=self.run_record("terrain_fusion")
        ortho=self.run_record("final_ortho",base,surface="stereo")
        new=dict(product(current),previous=[base])
        self.assertEqual(self.affected(None,new),{ortho["id"]:None})

    def test_cross_mode_check_preserves_indirect_dependents_not_ortho_consumers(self):
        first=self.run_record("stereo_dom")
        second=self.run_record("dem")
        check=self.run_record("height_check",first)
        self.run_record("dom_fusion",first)
        tuned=self.run_record("terrain_fusion",weight_source=dict(tune=dict(source=check)))
        old=dict(first,mode="stereo_dom",sources=[])
        new=dict(second,mode="dem",sources=[])
        self.assertEqual(self.affected(old,new),{check["id"]:None,tuned["id"]:"calibration"})

    def test_unchanged_fused_dem_requires_matching_consumed_layers(self):
        layers=[dict(role=r,step="merged",sha256=c*64)
                for r,c in (("product","a"),("fill","b"),("stereo","c"))]
        a=self.run_record("terrain_fusion")
        b=self.run_record("terrain_fusion",merged=layers)
        same=[dict(id="merged",sha256="a"*64,size=1)]
        old,new=dict(product(a),outputs=same),dict(product(b),outputs=same)
        self.run_record("height_check",dict(a,files=layers))
        mask=self.run_record("height_check",dict(a,files=[layers[0],dict(layers[1],sha256="e"*64)]))
        wrong=self.run_record("height_check",dict(a,files=[dict(layers[0],sha256="d"*64)]))
        malformed=self.run_record("height_check",dict(a,files=42))
        self.assertEqual(self.affected(old,new),{row["id"]:None for row in (mask,wrong,malformed)})
