"""控制网和平差等完整依赖规划。实际可运行的月球分支见 production_plan。"""

from .domain import ValidationError

NODES = {
    "mosaic": ("已有正射影像镶嵌 · 核对投影范围、单位、格距及重叠取值", ["input_audit"], None),
    "input_audit": ("输入审计", [], None),
    "camera_init": ("相机初始化与验证", ["input_audit"], "spiceinit"),
    "external_dem": ("指定参考地形与高程约定检查", ["input_audit"], None),
    "reference_ortho": ("参考地形正射", ["camera_init","external_dem"], "mapproject"),
    "external_dom": ("基于指定地形的 DOM 镶嵌与交付质检", ["reference_ortho"], None),
    "overlap": ("足迹与有效重叠评估", ["camera_init"], None),
    "seeding": ("提取特征与影像匹配", ["overlap"], None),
    "control_filter": ("控制网筛选", ["seeding"], None),
    "bundle": ("多景联合平差与相机版本管理", ["control_filter"], "jigsaw"),
    "stereo": ("立体处理", ["bundle"], "stereo"),
    "dem": ("DEM 生成与来源记录", ["stereo"], "point2dem"),
    "terrain_ortho": ("基于新地形的正射", ["dem"], "mapproject"),
    "dom": ("DOM 镶嵌与交付质检", ["terrain_ortho"], None),
}
TARGETS={"catalog":"input_audit","reference_ortho":"reference_ortho","stereo_dem":"dem","dom":"external_dom"}
STAGE_MODES={"mosaic":"mosaic","camera_init":"camera","external_dem":"ortho","reference_ortho":"ortho",
             "external_dom":"dom","stereo":"dem","dem":"dem","terrain_ortho":"stereo_dom","dom":"stereo_dom"}


def ancestors(target, nodes=NODES):
    ordered, visiting, done=[],set(),set()
    def visit(key):
        if key in visiting:
            raise ValidationError("工作流依赖存在环")
        if key in done:
            return
        if key not in nodes:
            raise ValidationError(f"未知的工作流节点：{key}")
        visiting.add(key)
        for dependency in nodes[key][1]:
            visit(dependency)
        visiting.remove(key);done.add(key);ordered.append(key)
    visit(target)
    return ordered


def plan(task, products, environment, target=None, reference_dem=None):
    target=target or TARGETS[task["goal"]]
    order=ancestors(target)
    dem_id=(task.get('reference_dem') or {}).get('product_id')
    selected=[p for p in products if p["selected"] and p.get('id')!=dem_id]
    problem_count=sum(bool(p.get("raster_read_error")) or p.get("availability") in
                      ("changed","metadata_changed","missing","not_file","inaccessible") for p in selected)
    label_count=sum(bool(p.get('label_review',{}).get('read')) for p in selected)
    conflicts=sum(bool(p.get('label_review',{}).get('conflicts')) for p in selected)
    wrong_target=sum(p.get('label_review',{}).get('target','').upper() not in ('','MOON') for p in selected)
    camera_passed=sum(p.get('camera_status')=='passed_single_point' for p in selected)
    camera_failed=sum(p.get('camera_status')=='failed' for p in selected)
    sampling={state:sum(p.get('camera_sampling_status')==state for p in selected)
              for state in ('measured','partial','failed')}
    sampling['not_checked']=len(selected)-sum(sampling.values())
    tools={tool["name"]:tool for tool in environment["tools"]}
    result=[]
    for key in order:
        label,dependencies,tool=NODES[key]
        mode=STAGE_MODES.get(key)
        status="separate_run"
        blockers=[]
        if key=="bundle":
            blockers.append("在控制网中选定有相机表的原幅 CUB 量测版本，检查锚景和共同形状面，再运行联合平差")
        if key=="overlap":
            blockers.append("可在本地输入的立体像对中评估共同覆盖和观测几何")
        if key=="seeding":
            blockers.append("在控制网中选择 2–64 景有共同纹理的本地影像，可独立构建")
        if key=="control_filter":
            blockers.append("在控制网中检查同名点分布和模型偏差，另存筛选版本后可用于双景或多景相对平差")
        if not selected:
            blockers.append("尚未选择输入产品")
        if key=="input_audit" and problem_count:
            blockers.append(f"有 {problem_count} 个所选输入的最后文件检查存在问题，请定位并更新后重新检查")
        if key=='input_audit':
            if target!='mosaic' and len(selected)>label_count:blockers.append(f'{len(selected)-label_count} 个所选输入尚未读取 PDS3/ISIS 标签；仪器和产品状态待核验')
            if conflicts:blockers.append(f'{conflicts} 个所选输入的标签与用户元数据冲突，请核对来源')
            if wrong_target:blockers.append(f'{wrong_target} 个所选输入的标签声明天体不是月球，不能进入当前月球流程')
        if tool and not tools.get(tool,{}).get("path"):
            blockers.append(f"当前搜索范围未找到 {tool}")
        elif tool:
            blockers.append(f"{tool} 已通过启动验证；仪器支持与任务辅助数据仍需验证" if tools[tool].get('runtime_status')=='passed' else f"{tool} 的启动、仪器支持及辅助数据尚未验证")
        if key=='reference_ortho':
            blockers.append('参考地形头部与声明已记录；相机版本、覆盖和质量仍待验证' if reference_dem and reference_dem.get('metadata_ready') else '请完成参考地形前置检查及相机版本验证')
        if key=='terrain_ortho':blockers.append('新测地形与平差后相机版本尚未验证')
        if key=='external_dem':
            blockers.extend(reference_dem.get('blockers',[]) if reference_dem else ['尚未指定和检查参考 DEM'])
            if reference_dem and reference_dem.get('metadata_ready'):blockers.append('参考地形头部与用户高程声明已记录；覆盖、空值和科学质量仍需核验')
        if key=='camera_init':
            if camera_failed:blockers.append(f'{camera_failed} 个输入的历史中心点相机诊断失败，请查看具体缺项日志')
            if camera_passed:blockers.append(f'{camera_passed} 个输入有历史单点诊断成功记录，不能代替全景覆盖、相机版本和质量验证')
            if len(selected)>camera_failed+camera_passed:blockers.append(f'{len(selected)-camera_failed-camera_passed} 个输入尚无中心点相机诊断记录')
        result.append({"id":key,"label":label,"dependencies":dependencies,"tool":tool,
                       "panel":"control-panel" if key in ("seeding","control_filter","bundle") else None,
                       "execution_status":status,"production_mode":mode,"quality_status":"not_evaluated",
                       "blockers":blockers})
    return {"target":target,"nodes":result,"selected_inputs":len(selected),"known_problem_inputs":problem_count,
            "label_review":{"read":label_count,"not_read":len(selected)-label_count,"conflicts":conflicts,"non_moon":wrong_target},"runnable":False,
            'reference_dem':reference_dem,
            'camera_diagnostics':{'historical_single_point_passed':camera_passed,'failed':camera_failed,'not_checked':len(selected)-camera_failed-camera_passed},
            'historical_camera_sampling':sampling,
            "notice":"仅为参考依赖规划，不会启动处理。指定 DEM 的 DOM 使用参考地形分支；立体 DEM 与新地形 DOM 保留独立依赖。"}
