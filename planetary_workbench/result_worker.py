"""Bounded read-only worker for registered lunar raster queries."""
import json
import os
from pathlib import Path
import select
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))

from osgeo import gdal
import result_raster as rr


def request(req):
    action=req["action"]
    if action in ("mesh","contours"):
        import result_terrain
        return getattr(result_terrain,action)(req)
    if action=="planar":
        import planar_samples
        return planar_samples.sample(req)
    if action in ("seam_preview","source_window"):
        import result_seams
        return result_seams.compare_inputs(req) if action=="source_window" else result_seams.preview(req)
    if action=="pair_window":
        import result_pair_window
        return result_pair_window.evaluate(req)
    if action=="terrain_review":
        import terrain_review
        return terrain_review.preview(req)
    if action=="terrain_fill_preview":
        import rework_raster
        return rework_raster.preview_fill(req)
    if action=="rematch_count":
        import rematch_raster
        return rematch_raster.preview(req)
    if action in ("transfer","screening"):
        import result_diagnostics as diagnostics
        return getattr(diagnostics,action)(req)
    if action in ("diagnose","issue_page","overlay"):
        import result_diagnostics as diagnostics
        return {"diagnose":diagnostics.diagnose,"issue_page":diagnostics.page,"overlay":diagnostics.overlay}[action](req)
    if action=="inspect":
        return rr.inspect(req["entry"])
    if action=="ground_pair":
        return rr.ground_pair(req)
    if action=="source_pair":
        return rr.source_pair(req)
    if action=="probe":
        return rr.probe(req)
    if action=="flag_seek":
        return rr.flag_seek(req)
    if action=="profile":
        return rr.profile(req)
    if action=="tile":
        return rr.tile(req)
    if action=="compare":
        return rr.compare(req)
    if action=="series":
        return rr.series(req)
    raise ValueError("未知的成果查询")


def serve():
    gdal.UseExceptions()
    gdal.SetCacheMax(96*1024**2)
    os.nice(6)
    with tempfile.TemporaryDirectory(prefix="lunar-view-") as tmp:
        os.chdir(tmp)
        os.environ.update(HOME=tmp,TMPDIR=tmp)
        gdal.SetConfigOption("CPL_TMPDIR",tmp)
        while select.select([sys.stdin],[],[],60)[0]:
            line=sys.stdin.buffer.readline(32*1024**2+1)
            if not line or not line.endswith(b"\n"):
                break
            try:
                result=request(json.loads(line))
                payload=(b"P"+result if isinstance(result,bytes) else
                         b"J"+json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode())
            except Exception as exc:
                payload=b"E"+(str(exc) or "请检查投影、原值文件和科研环境")[:500].encode("utf8","replace")
            sys.stdout.buffer.write(len(payload).to_bytes(4,"big")+payload)
            sys.stdout.buffer.flush()
        os.chdir(Path(tmp).parent)


if __name__=="__main__":
    serve()

