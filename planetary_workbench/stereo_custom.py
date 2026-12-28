"""用命令库显式登记的双向稠密视差方法，复用 ASP 配准和原始相机交会。"""
import re
import stat
from pathlib import Path

from .domain import ValidationError
from .auditstate import fingerprint


def example(prefix):
    if not prefix:
        raise ValidationError("请先在基础配置中选择安装了 GDAL、NumPy、OpenCV 的科研环境")
    return dict(id="sgbm", title="SGBM · 双向视差", stereo=True,
                program=str(Path(__file__).with_name("matcher_sgbm.py").resolve()),
                python=str(Path(prefix)/"bin/python"),prefix=str(prefix),
                brief="OpenCV SGBM 示例。输入两片已仿射极线校正的单波段 TIFF。按横向视差匹配，纵向视差为零，不能校正残余上下错位。需要 cv2、NumPy 和 GDAL。",
                parameters=[
                    dict(name="LEFT",type="input",required=True,suffixes=[".tif"],brief="基准影像"),
                    dict(name="RIGHT",type="input",required=True,suffixes=[".tif"],brief="待匹配影像"),
                    dict(name="DISPARITY",type="output",required=True,suffixes=[".tif"],brief="三波段视差"),
                    dict(name="RADIUS",type="integer",flag="--radius",minimum=8,maximum=256,preset="32",
                         brief="搜索半径，像元，取 8 的倍数"),
                    dict(name="BLOCK",type="integer",flag="--block",minimum=3,maximum=31,preset="5",
                         brief="相关窗口边长，像元，取奇数"),
                    dict(name="UNIQUENESS",type="integer",flag="--uniqueness",minimum=0,maximum=100,preset="10",
                         brief="唯一性比率，%") ])


def contract(fields):
    inputs, outputs = [], []
    for p in fields:
        if p["mode"]=="value":
            continue
        if (p["mode"] not in ("input","output") or p["multiple"]
                or p["suffixes"] and ".tif" not in p["suffixes"]):
            raise ValidationError("密集匹配只接受单选 TIFF 输入、TIFF 输出及普通参数")
        (inputs if p["mode"]=="input" else outputs).append(p["name"])
    if len(inputs)!=2 or len(outputs)!=1:
        raise ValidationError("密集匹配请按左右顺序设置两个任务影像输入和一个视差文件输出")
    return *inputs, outputs[0]


def available(store,disabled):
    from . import custom_library
    items=[]
    for row in custom_library.commands(store):
        if not row.get("stereo"):
            continue
        d=custom_library.detail(store,row["name"])
        items.append(dict(name=d["name"],title=d["title"],reason=disabled or d["reason"],
                          program=d["spec"]["program"],spec_id=fingerprint(d["spec"]),
                          fields=[p for p in d["parameters"] if p["mode"]=="value"]))
    return items


def options(raw):
    if (not isinstance(raw,dict) or set(raw)!={"name","spec_id","params","lr_px"}
            or not isinstance(raw["name"],str) or not re.fullmatch(r"custom_[a-z][a-z0-9_]{0,39}",raw["name"])
            or not isinstance(raw["spec_id"],str) or not re.fullmatch(r"[a-f0-9]{64}",raw["spec_id"])
            or type(raw["lr_px"]) not in (int,float) or not 0<raw["lr_px"]<=20
            or not isinstance(raw["params"],dict) or len(raw["params"])>64
            or any(not isinstance(v,str) or len(v)>2048 for v in raw["params"].values())):
        raise ValidationError("请重新选择已登记的密集匹配程序，往返差阈值应大于 0 且不超过 20 像元")
    return raw


def freeze(store,raw):
    from . import custom_library,command_custom
    from .command_jobs import CommandJobs
    from .production import digest
    definition=custom_library.detail(store,raw["name"])
    reason=CommandJobs.disabled_reason() or definition["reason"]
    if reason:
        raise ValidationError(reason)
    if not definition["spec"].get("stereo") or raw["spec_id"]!=fingerprint(definition["spec"]):
        raise ValidationError("密集匹配定义已变化，请刷新程序并复核参数")
    left,right,out=contract(definition["parameters"])
    params=custom_library.validate(definition,raw["params"],partial=True)
    values=custom_library.validate(definition,{**params,left:"left",right:"right",out:"disparity.tif"})
    values.update({left:"left.tif",right:"right.tif"})
    argv,extra=command_custom.compile_plan(definition,params,values,[])
    # Check the bundled example's own constraints before spending time on
    # camera preparation. Other registered programs define their own rules.
    if Path(definition["spec"]["program"])==Path(__file__).with_name("matcher_sgbm.py").resolve():
        for flag,divisor,remainder,label in (("--radius",8,0,"搜索半径应为 8 的倍数"),("--block",2,1,"窗口边长应为奇数")):
            if flag in argv:
                try:
                    valid=int(argv[argv.index(flag)+1])%divisor==remainder
                except (IndexError,ValueError):
                    valid=False
                if not valid:
                    raise ValidationError("SGBM "+label+"，请核对密集匹配参数")
    sha={path:digest(Path(path)) for path in extra["tools"]}
    return dict(name=raw["name"],title=definition["title"],argv=argv,tools=extra["tools"],sha256=sha,
                lr_px=raw["lr_px"],prefix=definition["prefix"],spec=definition["spec"])


def run(ctx,tool,args,trial):
    from . import production_checkpoints as cp, command_custom
    from .production import digest,document
    from .production_tools import ToolError
    from .command_jobs import CommandJobs
    plan=ctx.plan["matcher"]
    if CommandJobs.disabled_reason():
        raise ValidationError(CommandJobs.disabled_reason())
    command_custom.verify(plan["tools"])
    for path,expected in plan["sha256"].items():
        if digest(Path(path),ctx.poll)!=expected:
            raise ValidationError("密集匹配工具已更改，请重新检查方案")
    helper=Path(__file__).with_name("matcher_io.py")
    key=cp.binding(ctx,dict(args=args,adapter=digest(helper),version=1))
    start,prior=cp._restore(ctx,key) if not trial else (0,None)
    if start not in (0,1,4):
        raise ValidationError("自定义匹配的检查点阶段不一致")
    if not start:
        ctx.phase="仿射极线配准"
        ctx.command(tool,"--entry-point","0","--stop-point","1",*args)
        cp._check_stage(ctx.work/"pair",0)
        if not trial:
            prior=cp._save(ctx,key,0,None,start)
    if start<4:
        ctx.poll(True)
        ctx.command("python","-I","-B",str(helper),"prepare")
        for index,(name,a,b) in enumerate((("forward","L","R"),("reverse","R","L"))):
            ctx.phase=plan["title"]+(" · 反向" if index else " · 正向")
            folder=ctx.work/name
            folder.mkdir()
            for target,side in (("left",a),("right",b)):
                ctx.copy(ctx.work/"pair"/("run-"+side+".tif"),name+"/"+target+".tif")
            env=command_custom.environment(plan,folder)
            command_custom.verify(plan["tools"])
            ctx.invoke("custom",plan["argv"],folder,env,restricted=True)
            ctx.commands[-1]["matcher_stage"]=name
            output=folder/"disparity.tif"
            if (not output.exists() or output.resolve()!=output or not stat.S_ISREG((info:=output.stat()).st_mode)
                    or info.st_nlink!=1 or not 0<info.st_size<1024**3):
                raise ToolError("匹配程序须按输出参数生成独立三波段 Float32 TIFF 视差文件")
            ctx.copy(output,name+".tif")
        ctx.phase="双向一致性与掩膜检查"
        ctx.command("python","-I","-B",str(helper),str(plan["lr_px"]))
        ctx.commands[-1]["matcher_stage"]="check"
        cp._check_stage(ctx.work/"pair",3)
        if not trial:
            cp._save(ctx,key,3,prior,start)
    ctx.poll(True)
    ctx.phase="原始相机三角交会"
    ctx.command(tool,"--entry-point","5","--stop-point","6",*args)
    cp._check_stage(ctx.work/"pair",4)
    ctx.phase=None
    return start,document(ctx.work/"pair"/"crosscheck.json")
