"""将 ASP 的目标区域拆为同投影重叠窗口，逐块校验并在 GDAL 中取出不重叠的核心。"""
from pathlib import Path
import os

from .archive_files import attrs
from .auditstate import atomic_json
from .domain import ValidationError
from .production import digest, directory, document
from .production_checkpoints import binding, _root
from .production_grid import layout, tiles


def _verified(root, filenames, poll):
    try:
        files = document(root / (filenames[0]+".json"))["files"]
        if set(files) != set(filenames):
            return False
        for name, item in files.items():
            path = root / name
            if (path.is_symlink() or not path.is_file() or path.stat().st_size == 0
                    or attrs(path.stat()) != item["attrs"] or digest(path, poll) != item["sha256"]):
                return False
        return True
    except (ValueError, KeyError, TypeError, OSError):
        return False


def run(ctx, grid, outputs, command):
    """command 接收格网和文件名前缀。outputs 为 ASP 文件名后缀到合并文件名的映射。"""
    prior=None
    if getattr(ctx,"plan",{}).get("refresh") and ctx.step["kind"]=="ortho":
        from .production_refresh import projection_tile
        grid,prior=projection_tile(ctx,grid)
    if "tiling" not in grid:
        command(grid, Path(next(iter(outputs.values()))).stem.split("-")[0])
        return
    edge = grid["tiling"]["edge"]
    counts = grid["tiling"]
    # Legacy runs used every tile. Retain their checkpoint numbering. For
    # sparse grids independently regenerate the active set before any work.
    checked = (layout(grid,edge,support=counts.get("support_px")) if "active" in counts
               else layout(dict(grid,mask=None),edge))
    if counts != checked:
        raise ValidationError("有效分块与冻结范围不符，请重新检查方案")
    key = binding(ctx, {"grid": grid, "outputs": outputs, "version": 1})
    root = directory(_root(ctx,ctx.step["kind"]),key,True)
    prepared, reused, size = [], 0, 0
    for i, tile in enumerate(tiles(grid), 1):
        ctx.poll(True)
        stem = f"tile-{i:04d}"
        filenames = [stem+suffix for suffix in outputs]
        ctx.phase = f"分块 {i}/{counts['count']}"
        if prior:
            affected,path=prior
            x,y,w,h=tile["window"]
            l,t,m,n=affected
            if x>=l+m or y>=t+n or x+w<=l or y+h<=t:
                if outputs!={".tif":"projected.tif"}:
                    raise ValidationError("本次正射输出不支持原格复用")
                # stitch reads the registered grid via GDAL read-only and crops
                # this exact core. No hard links or shared outputs survive.
                (ctx.work/filenames[0]).symlink_to(path)
                prepared.append(dict(window=tile["window"],names=filenames))
                reused+=1
                ctx.save(checkpoint=dict(kind=ctx.step["kind"], step_id=ctx.step["id"],
                             label="复核原正射块",completed=i,total=counts["count"],reused=reused,bytes=size))
                continue
        if _verified(root, filenames, ctx.poll):
            reused += 1
        else:
            command(tile, stem)
            records = {}
            for filename in filenames:
                path = ctx.work / filename
                if path.resolve() != path or not path.is_file() or not path.stat().st_size:
                    raise ValidationError(f"第 {i} 块没有生成完整栅格，请检查覆盖范围和命令日志")
                with path.open("rb") as stream:
                    os.fsync(stream.fileno())
                data = root / filename
                path.replace(data)
                records[filename] = dict(sha256=digest(data, ctx.poll), attrs=attrs(data.stat()))
            atomic_json(root / (filenames[0]+".json"), {"files": records})
        # 只读同一文件系统的工作副本，合并失败时保留断点。
        for name in filenames:
            (ctx.work / name).symlink_to(root / name)
            size += (root / name).stat().st_size
        prepared.append(dict(window=tile["window"], names=filenames))
        ctx.save(checkpoint=dict(kind=ctx.step["kind"], step_id=ctx.step["id"],
                                 label="投影分块", completed=i, total=counts["count"], reused=reused, bytes=size))
    ctx.phase = "按原始分辨率合并分块"
    atomic_json(ctx.work / "request.json", dict(kind="stitch", grid=grid, tiles=prepared, outputs=list(outputs.values())))
    ctx.command("python", "-I", "-B", str(Path(__file__).with_name("production_raster.py")))
    ctx.phase = None
    for tile in prepared:
        for name in tile["names"]:
            (ctx.work / name).unlink()
