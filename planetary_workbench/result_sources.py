"""Open a pair of source windows from a frozen display and its own ortho run."""
from .domain import ValidationError
from .result_view import check_keys, number


def request(view, tid, rid, data):
    check_keys(data, ("version", "layer", "row", "column", "primary", "alternative", "radius"))
    if not isinstance(data["version"], str) or not data["version"]:
        raise ValidationError("请重新打开主景质量复核图")
    display = view.books.get(tid, rid, data["version"])
    selected = display.layer(data["layer"])
    step = selected["step"]
    if (selected["kind"] != "dom_fusion" or selected["role"] != "source_review"
            or not display.snap["options"].get("source_review")):
        raise ValidationError("请在已完成主景质量复核的显示图中选择有异源备选的像元")
    grid = display.grids[selected["grid"]]
    row = number(data["row"], 0, grid["height"]-1, True)
    col = number(data["column"], 0, grid["width"]-1, True)
    radius = number(data["radius"], 32, 128, True)
    if radius not in (32, 64, 128):
        raise ValidationError("请使用 65、129 或 257 像素的查看窗口")
    scenes = display.snap["scenes"]
    ids = [number(data[key], 1, len(scenes), True) for key in ("primary", "alternative")]
    if {scenes[n-1]["sensor"] for n in ids} != {"nac", "shadowcam"}:
        raise ValidationError("所选主景和备选需分别来自 NAC 与 ShadowCam")

    parents, refs = _originals(view, tid, display, step, grid, ids)
    for ref, role in zip(refs, ("source", "alternative_source"), strict=True):
        ref["labels"] = display.entry(step+"/"+role)
    req = dict(action="source_pair", row=row, column=col, radius=radius, sources=refs,
               entry=display.entry(data["layer"], mask=True))
    result = view.reader.run(view.prefix(), req)
    for book in (display, *parents.values()):
        book.verify()
    display.file(data["layer"])
    for ref,n in zip(refs,ids,strict=True):
        display.file(ref["labels"]["layer"]["id"])
        parents[scenes[n-1].get("source_run",display.snap["upstream"]["id"])].file(ref["entry"]["layer"]["id"])
    return result


def _originals(view, tid, display, step, grid, ids):
    from .dom_groups import origin
    scenes = display.snap["scenes"]
    parents={}
    def native(g):
        return {k:v for k,v in g.items() if k!="tiling"}
    refs = []
    records = display.steps[step]["result"]["display"]["sources"]
    if len(records) != len(scenes):
        raise ValidationError("主来源与原正射影像数量不一致，请核对原版")
    for n in ids:
        scene = scenes[n-1]
        link,local=origin(display.snap,scene)
        if link["id"] not in parents:
            parents[link["id"]]=view.books.get(tid,link["id"])
        parent=parents[link["id"]]
        if parent.state["hash"] != link["hash"]:
            raise ValidationError("原正射运行版本有变化，请重新核验")
        frozen = {item["id"]: item for item in link["files"]}
        key = local+"/product"
        raster = parent.entry(key)
        layer = raster["layer"]
        record = records[n-1]
        if (record["id"] != n or record["step"] != scene["step"] or record["product"] != scene["product"]
                or layer["step"] != local or layer["kind"] != "ortho" or layer["role"] != "product"
                or layer["sha256"] != frozen.get(key, {}).get("sha256")
                or layer["sensor"] != scene["sensor"] or layer["unit"] != scene["unit"]
                or native(parent.grids[layer["grid"]]) != native(grid)):
            raise ValidationError("原正射影像的身份、网格、单位或摘要与融合记录不符")
        refs.append(dict(index=n, product=record["product"], entry=raster))
    return parents, refs


def window(view, tid, rid, data):
    """Compare actual inputs and display contributions, without creating a production plan."""
    from .production_rework import check_window, _edit
    check_keys(data, ("version", "layer", "window"), ("vertices",))
    if not isinstance(data["version"], str) or not data["version"]:
        raise ValidationError("请重新打开原融合图")
    display = view.books.get(tid, rid, data["version"])
    selected = display.layer(data["layer"])
    scenes = display.snap.get("scenes")
    if (selected["kind"] != "dom_fusion" or selected["role"] != "product" or not scenes
            or display.snap["options"]["mode"] != "dom_fusion"):
        raise ValidationError("请在判读融合图中选择要复核的范围")
    check_window(data)
    x, y, w, h = data["window"]
    grid = display.grids[selected["grid"]]
    if x+w > grid["width"] or y+h > grid["height"]:
        raise ValidationError("接缝范围超出原图，请重新框选")
    if w*h > 1024**2 or w*h*len(scenes) > 16*1024**2:
        raise ValidationError("逐景对比的范围过大，请缩小到接缝附近再查看")
    step = selected["step"]
    parents, refs = _originals(view, tid, display, step, grid, range(1, len(scenes)+1))
    layers = {}
    for role in ("product", "source", "count", "weights"):
        link = step + "/" + role
        if link in display.layers:
            if display.layer(link)["grid"] != selected["grid"]:
                raise ValidationError("原判读图与来源网格不一致")
            layers[role] = str(display.file(link))
    inputs = [dict(step=sc["step"], ortho=ref["entry"]["path"])
              for sc, ref in zip(scenes, refs, strict=True)]
    vertices = _edit(data["window"], grid, dict(data, step=step, action="lock"))["vertices"]
    req = dict(action="source_window", grid=grid, window=data["window"], vertices=vertices,
               layers=layers, inputs=inputs)
    result = view.analysis.run(view.prefix(), req, seconds=60)
    display.verify()
    for parent in parents.values():
        parent.verify()
    for role in layers:
        display.file(step + "/" + role)
    for scene,ref in zip(scenes,refs,strict=True):
        parents[scene.get("source_run",display.snap["upstream"]["id"])].file(ref["entry"]["layer"]["id"])
    return result
