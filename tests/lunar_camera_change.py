"""Opt-in camera replacement on a five-image scratch library.

Uses only a saved training solution and an independently recalculated survey.
No independent validation data are used for setup or to trigger production.
"""
from argparse import ArgumentParser
from pathlib import Path
import re
import time

from planetary_workbench import camera_change as change, compute_queue as queue, production
from planetary_workbench.auditstate import atomic_json, fingerprint
from planetary_workbench.domain import ConflictError, ValidationError
from planetary_workbench.production import document
from planetary_workbench.service import WorkbenchService


def history(base, ids):
    return {ident:[production.digest(base/ident/name) for name in ("snapshot.json","state.json")] for ident in ids}


def prepare(root, app, tag):
    source = document(root/"review-dom.json")
    upgrade = document(root/"laser-transverse.json")
    tid, rid, selected = source["task"], source["id"], upgrade["solution"]
    assert tid == upgrade["task"]
    base = change.folder(root/"app", tid)
    catalog = change.catalog(app, tid, rid)
    assert catalog["source"] == document(root/"review-batch.json")["id"]
    assert any(i["binding"] == selected for i in catalog["candidates"])
    old = history(base, [catalog["source"], *(d["id"] for d in catalog["descendants"]["runs"])])
    post = {k:catalog[k] for k in ("source","hash","revision")}
    preview = change.preview(app, tid, rid, dict(post, binding=selected))
    report = preview["impact"]
    print("prior", report["previous"]["id"], "new", selected["id"], "existing runs", len(old))
    print("images", [(i["name"],i["reasons"]) for i in report["cameras"]])
    assert len(report["pairs"]) == 3 and len(report["cameras"]) == 5
    assert "camera_review" not in preview["options"] and report["previous_review"]
    assert rid != post["source"] and rid in old
    opts = dict(preview["options"], camera_change=preview["reference"], camera_solution=selected,
                confirm_calibrated=True)
    for changed in (opts, dict(opts, camera_review=report["previous_review"])):
        try:
            app.production.plan(tid, changed)
        except (ValidationError, ConflictError) as e:
            print("refused", e)
        else:
            raise AssertionError("old or missing camera survey accepted")
    engine = app.smart.cameras
    progress = engine._progress
    def track(**kw):
        if kw.get("stage"):
            print(kw["stage"], kw.get("completed",""))
        progress(**kw)
    engine._progress = track
    survey = engine.run(tid, dict(ids=opts["image_ids"], binding=selected, revision=post["revision"],
                                  settings=preview["review"]))
    receipt = engine.apply(tid, dict(token=survey["token"]))
    assert receipt["hash"] != report["previous_review"]
    assert opts["pairs"] == receipt["pairs"]
    assert receipt["spacing"] == opts["resolution_m"]
    print("revised forecast",receipt["coverage"],survey["areas"],"reused scenes",survey["reused"])
    opts.update(camera_review=receipt["hash"], pairs=receipt["pairs"])
    plan = app.production.plan(tid, opts)
    assert plan["runnable"],plan["blockers"]
    frozen = plan["snapshot"]
    assert frozen["camera_change"]["binding"] == selected
    assert frozen["camera_review"]["hash"] == receipt["hash"]
    assert frozen["camera_solution"]["binding"] == selected
    assert frozen["camera_change"]["current_pairs"] == receipt["pairs"]
    assert not frozen["options"]["bundle"] and not frozen.get("control_network")
    assert history(base,old) == old
    data = dict(task=tid, source=rid, options=opts, hash=plan["hash"], original=old)
    print("plan",plan["hash"],plan["snapshot"]["budget"])
    atomic_json(tag,data)
    return data


def enqueue(app, tag, data):
    q = app.compute
    tid = data["task"]
    work = dict(engine="production", payload=dict(options=data["options"], hash=data["hash"]))
    quote = q.quote(tid, work)
    assert not quote["wait"], quote["wait"]
    held = q.add(tid, dict(work, resources=quote["info"]["minimum"], priority=1))
    key = held["id"]
    try:
        choices = q.request(tid,"chain_defaults",dict(id=key))
        assert choices["previous"]["source"] == data["options"]["camera_change"]["source"]
        route = next(r for r in choices["previous"]["items"] if r["id"] == data["source"])
        recipe = dict(coverage=85., stages=route["stages"])
        terrain, ortho, dom = [v["settings"] for v in recipe["stages"]]
        assert terrain["conflict_m"] == 10 and terrain["min_points"] == 0
        assert ortho["trace_m"] == 120 and ortho["surface"] == "stereo" and ortho["resolution_m"] == 2
        assert dom["blend"] == "multiscale"
        review = q.request(tid,"chain_check",dict(id=key, recipe=recipe))
        print("approved stages",review["labels"],"MB",review["recipe"]["estimated_mib"])
        approved=q.request(tid,"chain_save",dict(id=key, recipe=recipe, hash=review["hash"]))
        atomic_json(tag, dict(data, order=key))
    except Exception:
        q.update(tid,dict(id=key,action="remove"))
        raise
    q.update(tid, dict(id=key, action="start",chain_approval=approved["chain_approval"]))
    print("started",key)


def replay(root, app, tag, args):
    data = document(tag)
    if args.start:
        assert "order" not in data, "use --watch to follow an existing job"
        enqueue(app, tag, data)
    app.results.close()
    data = document(tag)
    tid, key, options = data["task"], data["order"], data["options"]
    app = WorkbenchService(root/"app")
    q = app.compute
    q.ensure()
    previous = None
    last = ""
    n = 0
    end = time.monotonic() + 5400
    base = change.folder(root/"app",tid)
    while time.monotonic() < end:
        with q.store.connection() as db:
            rec = queue.entry(db, key)
        rid = rec.get("run_id")
        if last != rec["message"]:
            print(rec["status"], rec["message"], rid, flush=True)
            last = rec["message"]
        if rec["status"] in queue.PENDING:
            if args.pause and not n and rec["status"]=="running" and not data.get("paused"):
                running = production.read_status(base/rid)
                sub = running.get("checkpoint") or {}
                if (any(item["kind"]=="dem" for item in running["completed"])
                        and sub.get("kind")=="stereo" and sub["completed"]>=1 and not rec.get("request")):
                    print("pause after the first pair and part of next pair", sub)
                    q.update(tid,dict(id=key,action="pause"))
            time.sleep(.8)
            continue
        if rec["status"]=="paused" and args.pause and n==0:
            native = app.production.detail(tid,rid)
            assert native["branch_checkpoints"] and not native["invalid_steps"]
            data["paused"] = {i["id"]:fingerprint(i) for i in native["completed"]}
            data["resume_id"] = rid
            atomic_json(tag,data)
            print("verified steps before restart",list(data["paused"]))
            app.results.close()
            app = WorkbenchService(root/"app")
            q = app.compute
            q.update(tid, dict(id=key,action="retry",chain_approval=queue.public(rec)["chain_approval"]))
            continue
        assert rec["status"] == "succeeded", rec["message"]
        native = app.production.detail(tid,rid)
        assert native["status"] == "succeeded" and not native["invalid_steps"]
        assert native["compute"]["ticket"] == rec["allocation"]["ticket"]
        snap = native["snapshot"]
        mode = snap["options"]["mode"]
        assert mode == ("dem","terrain_fusion","final_ortho","dom_fusion")[n]
        binding = (snap.get("camera_solution") or {}).get("binding") or snap.get("binding")
        assert binding == options["camera_solution"]
        assert rid not in data["original"]
        if previous is None:
            assert native["hash"] == data["hash"]
            assert snap["camera_review"]["hash"] == options["camera_review"]
            assert all(p["status"]=="succeeded" for p in native["pair_results"])
            if data.get("paused"):
                assert rid == data["resume_id"]
                done = {i["id"]:fingerprint(i) for i in native["completed"]}
                assert all(done[k]==v for k,v in data["paused"].items())
                assert set(data["paused"]).issubset(native["reused_steps"])
                print("reused after restart",native["reused_steps"])
        else:
            assert snap["upstream"]["id"] == previous
            assert snap["upstream"]["hash"] == prior_hash
            assert rec["precursor"] == prior_key and rec["root"] == data["order"]
        print("accepted",mode,"run",rid,"steps",len(native["completed"]),"peak MiB",rec["peak_mib"])
        atomic_json(root/(args.name+"-"+mode+".json"),dict(id=rid,hash=native["hash"],task=tid))
        n += 1
        if not rec.get("successor"):
            break
        previous, prior_hash, prior_key = rid, native["hash"], key
        key = rec["successor"]
    assert n == 4
    assert history(base, data["original"]) == data["original"]
    if args.pause:
        assert data.get("paused")
    print("original plans and records intact",len(data["original"]))
    app.results.close()


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("name")
    p.add_argument("--prepare",action="store_true")
    p.add_argument("--start",action="store_true")
    p.add_argument("--watch",action="store_true")
    p.add_argument("--pause",action="store_true")
    args = p.parse_args()
    root = args.root.resolve()
    assert root.is_relative_to(Path(__file__).resolve().parents[1]/"tmp/v025-check")
    assert re.fullmatch("[a-z0-9-]{1,38}",args.name)
    tag = root/(args.name+".json")
    app = WorkbenchService(root/"app")
    if args.prepare:
        assert not tag.exists()
        prepare(root,app,tag)
    if args.start or args.watch:
        replay(root,app,tag,args)
    app.results.close()


if __name__=="__main__":
    main()
