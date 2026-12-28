"""区分已安装、缺失与尚未验证；检测不运行激活脚本或科学处理。"""

import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path
from itertools import islice

from .store import now

TOOL_SPECS=(("spiceinit","相机初始化","isis"),("jigsaw","ISIS 平差","isis"),
    ("bundle_adjust","ASP 平差","stereo-pipeline"),("stereo","ASP 立体处理","stereo-pipeline"),
    ("point2dem","ASP DEM 生成","stereo-pipeline"),("mapproject","ASP 正射","stereo-pipeline"))


def small_json(path,limit=1024**2):
    if path.stat().st_size>limit:raise ValueError("文件过大")
    # 工作台配置由 atomic_json 以 UTF-8 写出，重开时与桌面语言环境无关。
    value=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value,dict):raise ValueError("配置必须为对象")
    return value


def activation_values(prefix):
    """仅解析白名单变量的字面量赋值，不 source/eval，不执行命令替换。"""
    result={}
    root=prefix/"etc"/"conda"/"activate.d"
    try:files=sorted(islice(root.glob("*.sh"),32))
    except OSError:return result
    pattern=re.compile(r'''^\s*(?:export\s+)?(ISISROOT|ISISDATA|ISISTESTDATA)\s*=\s*(?:"([^"\n]*)"|'([^'\n]*)'|([^\s#]+))\s*(?:#.*)?$''')
    for path in files:
        try:
            if path.stat().st_size>65536:continue
            lines=path.read_text(encoding="utf-8",errors="replace").splitlines()
            if any(re.match(r'^\s*(if|elif|else|fi|for|while|case|function)\b',line) for line in lines):continue
            for line in lines:
                match=pattern.fullmatch(line)
                if not match:continue
                value=next(v for v in match.groups()[1:] if v is not None)
                for token,replacement in [("${CONDA_PREFIX}",str(prefix)),("$CONDA_PREFIX",str(prefix)),("${HOME}",str(Path.home())),("$HOME",str(Path.home()))]:value=value.replace(token,replacement)
                if any(symbol in value for symbol in ("$","`","\x00")):continue
                value=str(Path(value).expanduser())
                if Path(value).is_absolute():result[match[1]]={"path":value,"source":"activation_literal","source_file":str(path)}
        except (OSError,ValueError):continue
    return result


def package_record(prefix,name):
    records=[]
    for path in islice((prefix/"conda-meta").glob(name+"-*.json"),8):
        try:
            data=small_json(path)
            if data.get("name")==name and isinstance(data.get("version"),str):
                records.append({"version":data["version"],"build":data.get("build"),"source":str(path)})
        except (OSError,ValueError):continue
    if len(records)==1:return records[0]
    return {"version":None,"build":None,"source":None,"conflict":len(records)>1}


def find_prefixes(tool_bins=(),profile=None):
    paths=[]
    if profile and profile.get("prefix"):paths.append(Path(profile["prefix"]))
    paths.extend(Path(value).expanduser().parent for value in tool_bins)
    for variable in ("CONDA_PREFIX","ISISROOT"):
        if os.environ.get(variable):paths.append(Path(os.environ[variable]))
    home = Path.home()
    roots=[home/d for d in ("miniconda3/envs","anaconda3/envs","miniforge3/envs","mambaforge/envs",
                            ".conda/envs",".local/share/mamba/envs","micromamba/envs","crater-envs")]
    if os.environ.get("MAMBA_ROOT_PREFIX"):
        roots.append(Path(os.environ["MAMBA_ROOT_PREFIX"])/"envs")
    roots.extend(Path(value) for value in os.environ.get("CONDA_ENVS_PATH","").split(os.pathsep)
                 if value and Path(value).is_absolute())
    roots.extend((Path("/opt/conda/envs"),Path("/opt/miniforge3/envs")))
    for root in roots:
        try:paths.extend(sorted(path for path in islice(root.iterdir(),128) if path.is_dir()))
        except OSError:pass
    registry=home/".conda/environments.txt"
    try:
        if registry.is_file() and registry.stat().st_size <= 65536:
            # 每行即环境路径。只移除换行，去掉尾空格会改指相邻的另一套工具。
            paths.extend(Path(line) for line in registry.read_text(encoding="utf-8").split("\n")[:256]
                         if "\x00" not in line and Path(line).is_absolute())
    except (OSError,UnicodeError):pass
    for name in ("spiceinit","stereo"):
        found=shutil.which(name)
        if found:paths.append(Path(found).parent.parent)
    unique=[]
    for path in paths:
        normalized=path.absolute()
        if normalized not in unique:unique.append(normalized)
    return unique


def base_data_status(root):
    if root is None:return {"status":"not_located","detail":"尚未定位 ISIS 数据目录"}
    root=Path(root)
    if not root.is_dir():return {"status":"missing","detail":"配置的数据目录不存在"}
    required=[("lsk","*.tls"),("pck","*.tpc")];missing=[]
    for directory,pattern in required:
        try:present=any(path.is_file() and path.stat().st_size>0 for path in islice((root/"base"/"kernels"/directory).glob(pattern),40))
        except OSError:present=False
        if not present:missing.append(f"base/kernels/{directory}/{pattern}")
    return {"status":"missing" if missing else "present_basic",
            "detail":"缺少基础关键文件："+"、".join(missing) if missing else "基础 LSK/PCK 结构已发现；完整性及任务时间覆盖尚未验证","missing":missing}


def signature(report):
    tools=[]
    for tool in report["tools"]:
        try:stat=Path(tool["path"]).stat();identity=[stat.st_size,stat.st_mtime_ns]
        except (OSError,TypeError):identity=None
        tools.append([tool["name"],tool["path"],tool["version"],identity])
    support=[]
    for name in ('python','downloadIsisData','rclone','campt','../config/rclone.conf','../etc/isis/rclone.conf'):
        path=Path(report['selected_prefix'])/'bin'/name if report['selected_prefix'] else None
        try:stat=path.stat();identity=[str(path),stat.st_size,stat.st_mtime_ns]
        except (OSError,AttributeError):identity=None
        support.append([name,identity])
    value={"prefix":report["selected_prefix"],"variables":{x["name"]:x["path"] for x in report["auxiliary"]},"tools":tools,'support':support,
           'packages':[{k:p.get(k) for k in ('name','version','build','release_stage','conflict')} for p in report.get('packages',[])],
           'camera_models':report.get('camera_model_packages',[])}
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def probe(data_dir,tool_bins=(),profile=None,validation=None):
    from .data_inventory import storage_warning
    data_dir=Path(data_dir);profile=profile or {};prefixes=find_prefixes(tool_bins,profile)
    def tool_count(prefix):return sum((prefix/"bin"/name).is_file() and os.access(prefix/"bin"/name,os.X_OK) for name,_,_ in TOOL_SPECS)
    def score(prefix):
        count=tool_count(prefix)
        if not count:return int((prefix/'isis_version.txt').is_file())
        return count*100+sum((prefix/'bin'/n).is_file() for n in
                             ("python","campt","rclone","gdalinfo","shadowcamcal","lronaccal","mapproject_single")) + int((prefix/'isis_version.txt').is_file())
    selected=Path(profile["prefix"]) if profile.get("prefix") else max(prefixes,key=score,default=None)
    if selected is not None and not profile.get("prefix") and score(selected)==0:selected=None
    records={name:package_record(selected,name) if selected else {"version":None,"build":None,"source":None} for name in ("isis","stereo-pipeline")}
    if selected:
        try:
            path=selected/"isis_version.txt"
            if path.stat().st_size<=16384:
                lines=path.read_text(encoding="utf-8").splitlines();match=re.match(r"(\d+\.\d+\.\d+)",lines[0])
                if match:
                    record=records["isis"];record["version_file"]=str(path);record["release_stage"]=lines[2].split("#")[0].strip() if len(lines)>2 else None
                    if record["version"] and record["version"]!=match[1]:record["conflict"]=True
                    record["version"]=record["version"] or match[1]
        except (OSError,IndexError,UnicodeError):pass
    tools=[]
    for name,purpose,family in TOOL_SPECS:
        found=str(selected/"bin"/name) if selected and (selected/"bin"/name).is_file() and os.access(selected/"bin"/name,os.X_OK) else None
        record=records[family]
        tools.append({"name":name,"purpose":purpose,"path":found,"package":family,
            "status":"found_unverified" if found else "missing_in_selected_environment",
            "version":record["version"],"version_source":record.get("source") or record.get("version_file"),"runtime_status":"not_verified"})
    activation=activation_values(selected) if selected else {}
    data_path=profile.get("isisdata") or os.environ.get("ISISDATA") or activation.get("ISISDATA",{}).get("path")
    source="application_profile" if profile.get("isisdata") else "process_environment" if os.environ.get("ISISDATA") else activation.get("ISISDATA",{}).get("source")
    if not profile.get("isisdata") and (not data_path or not Path(data_path).is_dir()):
        choices=[Path.home()/name for name in ("isisdata","ISIS_DATA","isis_data","ISISDATA",".Isis/data")]
        if selected:choices.extend([selected/"data",selected/"share/isis/data",selected/"isisdata"])
        candidates=[p for p in choices if (p/"base").is_dir() or (p/"kplo/kernels").is_dir() or (p/"lro/kernels").is_dir()]
        if candidates:
            data_path=str(max(candidates,key=lambda p:(base_data_status(p)["status"]=="present_basic",
                                                   sum((p/m/"calibration").is_dir() for m in ("lro","kplo")))))
            source="conventional_directory"
    auxiliary=[]
    for key in ("ISISROOT","ISISDATA","ISISTESTDATA"):
        if key=="ISISROOT":value=str(selected) if selected else None;origin="selected_installation"
        elif key=="ISISDATA":value=data_path;origin=source
        else:value=os.environ.get(key) or activation.get(key,{}).get("path");origin="process_environment" if os.environ.get(key) else activation.get(key,{}).get("source")
        exists=bool(value and Path(value).is_dir())
        auxiliary.append({"name":key,"path":value,"exists":exists,"source":origin,"process_value":os.environ.get(key),
            "status":"located" if exists else "optional_not_configured" if key=="ISISTESTDATA" else "missing" if value else "not_located",
            "required":key!="ISISTESTDATA","coverage_status":"not_verified"})
    disk=shutil.disk_usage(data_dir);base=base_data_status(data_path)
    report={"checked_at":now(),"selected_prefix":str(selected) if selected else None,
        "profile_registered":bool(profile.get("prefix")),"candidates":[{"prefix":str(p),"tools_found":tool_count(p)} for p in prefixes if score(p)],
        "packages":[{"name":name,**record} for name,record in records.items()],
        'camera_model_packages':[{'name':name,**(package_record(selected,name) if selected else {'version':None,'build':None})} for name in ('ale','usgscsm')],
        "tools":tools,"auxiliary":auxiliary,"base_data":base,
        "mission_data":{"kplo":{"path":str(Path(data_path)/"kplo") if data_path else None,"present":bool(data_path and (Path(data_path)/"kplo"/"kernels").is_dir()),"required":False,"coverage_status":"not_verified"}},
        "system":{"platform":platform.platform(),"architecture":platform.machine(),"python":platform.python_version(),"python_path":sys.executable,"cpu_count":os.cpu_count(),"display_configured":bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")),"desktop_binding_found":importlib.util.find_spec("gi") is not None},
        "storage":{"path":str(data_dir.resolve()),"writable":os.access(data_dir,os.W_OK),"free_bytes":disk.free,"total_bytes":disk.total,"warning":storage_warning(data_dir,disk.free)},
        "discovered_or_configured_bins":[str(p/"bin") for p in prefixes],
        "process_audit":{"status":"unknown","detail":"尚未对宿主科研队列进行审计；检测结果不代表可以占用计算资源。"},
        "notes":["版本来自包元数据和 ISIS 版本文件；仅路径和元数据存在不等于工具运行或科学依赖验证通过。","读取激活脚本中的安全字面量配置，不执行脚本，不修改全局环境。","ISISTESTDATA 是可选测试数据；ShadowCam 仪器数据使用 kplo 目录。","基础数据结构检查不代表指定观测的 SPICE 时间覆盖已齐备。"]}
    fingerprint=signature(report);report["fingerprint"]=fingerprint
    report["support_tools"]=[{"name":name,"present":bool(selected and (selected/"bin"/name).is_file() and os.access(selected/"bin"/name,os.X_OK))} for name in ("python","downloadIsisData","rclone","campt")]
    from .isis_download import data_config
    config=data_config(selected) if selected else None
    report['data_configuration']={'path':str(config) if config else None,'present':config is not None}
    receipts=validation.get("tools") if validation and validation.get("fingerprint")==fingerprint else None
    if isinstance(receipts,list) and all(isinstance(row,dict) and isinstance(row.get("name"),str)
            and row.get("status") in ("passed","failed","missing","not_verified") for row in receipts):
        checks={item["name"]:item for item in receipts}
        for tool in tools:tool["runtime_status"]=checks.get(tool["name"],{}).get("status","not_verified")
        report["validation"]=validation
    else:report["validation"]=None
    download_ready=all(item['present'] for item in report['support_tools'] if item['name']!='campt') and config is not None
    report["actions"]=[{"id":"configure","label":"一键接入检测配置","enabled":selected is not None},
        {"id":"verify","label":"验证工具能否启动","enabled":selected is not None},
        {"id":"install_software","label":"一键补充隔离处理环境","enabled":any(not tool['path'] or tool['runtime_status']=='failed' for tool in tools) or any(not item['present'] for item in report['support_tools']) or config is None},
        {"id":"prepare_base","label":"一键补充 ISIS 基础数据","enabled":base["status"]!="present_basic" and all(tool['path'] for tool in tools) and download_ready},
        {"id":"prepare_kplo","label":"按需补充 ShadowCam 数据","enabled":not report['mission_data']['kplo']['present'] and all(tool['path'] for tool in tools) and download_ready}]
    return report
