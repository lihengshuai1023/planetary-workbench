"""环境接入及缺项补充。只写工作台独立目录，不修改已有科研环境。"""

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
import uuid
from pathlib import Path

from .auditstate import atomic_json
from .domain import ValidationError
from .environment import probe,small_json,signature,TOOL_SPECS,base_data_status
from .store import now

KINDS=("setup","install_software","prepare_base","prepare_kplo")
CHANNELS=("nasa-ames-stereo-pipeline","usgs-astrogeology","conda-forge")
MAMBA_URL="https://conda.anaconda.org/conda-forge/linux-64/micromamba-2.3.3-0.tar.bz2"
MAMBA_SHA="e7274528ceb9c20d048a428d6c22d7e02e268f8ffb762c4c365422347c8b8ba2"


def child_environment(prefix,data=None):
    value=os.environ.copy();prefix=Path(prefix)
    value.update(PATH=str(prefix/"bin")+os.pathsep+value.get("PATH",""),CONDA_PREFIX=str(prefix),ISISROOT=str(prefix),
                 QT_QPA_PLATFORM="offscreen",OMP_NUM_THREADS="1",OPENBLAS_NUM_THREADS="1")
    if data:value["ISISDATA"]=str(data)
    for key,relative in [("PROJ_DATA","share/proj"),("GDAL_DATA","share/gdal")]:
        if (prefix/relative).is_dir():value[key]=str(prefix/relative)
    value.pop("PYTHONPATH",None);value.pop("PYTHONHOME",None)
    return value


class DependencySpaceError(ValidationError):
    def __init__(self, free_bytes, minimum_free_bytes):
        self.issue = {"free_bytes": free_bytes, "minimum_free_bytes": minimum_free_bytes}
        super().__init__("磁盘空间低于补充计划预留要求，未开始安装")


class DependencyManager:
    def __init__(self,data_dir,tool_bins=()):
        self.data_dir=Path(data_dir).resolve();self.root=self.data_dir/"dependencies";self.tool_bins=tuple(tool_bins)

    def profile(self):
        try:
            value=small_json(self.root/"profile.json",16384)
            if not isinstance(value.get("prefix"),str) or "\x00" in value["prefix"] or not Path(value["prefix"]).is_absolute():return {}
            if value.get("isisdata") is not None and (not isinstance(value["isisdata"],str) or "\x00" in value["isisdata"] or not Path(value["isisdata"]).is_absolute()):return {}
            return value
        except (OSError,ValueError):return {}

    def report(self):
        try:validation=small_json(self.root/"validation.json",262144)
        except (OSError,ValueError):validation=None
        return probe(self.data_dir,self.tool_bins,self.profile(),validation)

    def configure(self,payload,expected_fingerprint=None):
        if not isinstance(payload,dict) or set(payload)!={"prefix","isisdata"}:raise ValidationError("需要处理环境和 ISIS 数据路径")
        prefix=payload["prefix"];data=payload["isisdata"]
        if not isinstance(prefix,str) or not Path(prefix).is_absolute() or not (Path(prefix)/"bin").is_dir():raise ValidationError("处理环境必须是包含 bin 的绝对目录")
        if data is not None and (not isinstance(data,str) or not Path(data).is_absolute() or not Path(data).is_dir()):raise ValidationError("ISIS 数据路径必须是已存在的绝对目录，或留空")
        self.root.mkdir(parents=True,exist_ok=True)
        with (self.root/'profile.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            if expected_fingerprint is not None and self.report()['fingerprint']!=expected_fingerprint:
                raise ValidationError('补充期间工作台环境配置已变化，未覆盖新配置；已准备文件保留')
            atomic_json(self.root/"profile.json",{"prefix":str(Path(prefix).absolute()),"isisdata":data,"configured_at":now()})
        return self.report()

    def verify(self,profile_override=None,persist=True):
        report=probe(self.data_dir,self.tool_bins,profile_override) if profile_override is not None else self.report();prefix=report["selected_prefix"]
        if not prefix:raise ValidationError("请先定位或补充处理环境")
        data=next(item["path"] for item in report["auxiliary"] if item["name"]=="ISISDATA")
        checks=[]
        with tempfile.TemporaryDirectory(prefix="planetary-tool-check-") as scratch:
            for tool in report["tools"]:
                item={"name":tool["name"],"status":"missing","detail":"当前处理环境未找到工具"}
                if tool["path"]:
                    arguments=[tool["path"],"-help" if tool["package"]=="isis" else "--version"]
                    try:
                        with tempfile.TemporaryFile() as output:
                            env=child_environment(prefix,data);env['HOME']=scratch
                            result=subprocess.run(arguments,cwd=scratch,env=env,stdout=output,stderr=subprocess.STDOUT,timeout=25)
                            output.seek(0);text=output.read(16384).decode("utf-8",errors="replace")
                        item.update(status="passed" if result.returncode==0 and text.strip() else "failed",exit_code=result.returncode,detail=text[:1500])
                    except (OSError,subprocess.TimeoutExpired) as exc:item.update(status="failed",detail=str(exc))
                checks.append(item)
        value={"checked_at":now(),"fingerprint":signature(report),"tools":checks,"scope":"仅帮助/版本启动验证，不运行影像处理，不代表相机和 SPICE 时间覆盖合格"}
        from .basic_setup import software, verify_science
        if all(item["status"] != "missing" for item in software(report)):
            value["science_status"] = "passed" if verify_science(prefix, data) else "failed"
            value["scope"] += "；包括科研 Python 模块和 SIFT 接口"
        if persist:
            self.root.mkdir(parents=True,exist_ok=True);atomic_json(self.root/"validation.json",value)
            return self.report()
        return probe(self.data_dir,self.tool_bins,profile_override,value)

    def plan(self,kind,repair=None):
        if kind not in KINDS:raise ValidationError("不支持的补充项目")
        report=self.report()
        if kind=="setup":
            from .basic_setup import plan
            return plan(self,report)
        if kind=="install_software" and all(tool["path"] and tool["runtime_status"]!="failed" for tool in report["tools"]) and all(item['present'] for item in report['support_tools']) and report['data_configuration']['present']:
            raise ValidationError("已发现完整工具集，请先接入并验证，不需要重复安装")
        if kind!="install_software" and not all(tool["path"] for tool in report["tools"]):raise ValidationError("请先补充软件环境")
        if kind=="prepare_base" and report["base_data"]["status"]=="present_basic" and not repair:raise ValidationError("已找到基础关键数据，无需重复补充")
        if kind=="prepare_kplo" and report["mission_data"]["kplo"]["present"] and not repair:raise ValidationError("已找到 kplo 数据目录；时间覆盖应按具体观测检查，不应整包重下")
        plan_id=str(uuid.uuid4());target=self.root/"jobs"/plan_id
        data=next(item["path"] for item in report["auxiliary"] if item["name"]=="ISISDATA")
        value={"id":plan_id,"kind":kind,"created_at":now(),"fingerprint":report["fingerprint"],"prefix":report["selected_prefix"],"previous_data":data,"tool_bins":list(map(str,self.tool_bins)),
            "destination":str(target/("environment" if kind=="install_software" else "isisdata")),
            "title":{"install_software":"安装独立 ISIS 10.0.0 / ASP 3.7.0 环境","prepare_base":"补充 ISIS 基础数据","prepare_kplo":"补充 ShadowCam / KPLO 数据"}[kind],
            "source":"NASA Ames / USGS / conda-forge" if kind=="install_software" else "已安装 ISIS 的官方 downloadIsisData 来源配置",
            "estimated_bytes":None,"size_note":"软件求解或远程列举后才能确定体积。数据执行时先查询体积，不足则停止；软件至少预留20 GiB。仪器组尚未按观测时间裁剪。",
            "minimum_free_bytes":(20 if kind=="install_software" else 10)*1024**3,
            "versions":{"isis":"10.0.0 asp build","stereo-pipeline":"3.7.0"},
            "notice":"写入工作台的新目录；不覆盖原环境或原数据。完成并验证后才切换工作台配置。科学任务时间覆盖另行检查。"}
        if repair:
            value['repair']=repair;value['title']='修复任务缺项：'+value['title']
            value['minimum_free_bytes']=64*1024**2
            value['size_note']='执行前查询具体缺核文件的远端体积；只下载该版本，另预留 64 MiB。远端文件不可获取则停止，不自动替换其他版本。'
            value['notice']='仅查询和下载明确缺失的一个 SPICE 文件；其余数据建立只读链接。核对远端体积、下载文件及中心点诊断后才切换工作台配置；不会改写原 CUB。'
        if platform.system()!='Linux' or platform.machine() not in ("x86_64","amd64"):raise ValidationError("当前自动补充仅支持 Linux x86_64，可手动接入已有环境")
        target.mkdir(parents=True);atomic_json(target/"plan.json",value)
        return value

    def plan_camera_repair(self,task_id,product):
        from .camera_diagnostic import missing_kernel_hint
        from .filechecks import inspect_reference
        report=self.report();diagnostic=product['metadata'].get('camera_diagnostic')
        if not diagnostic or diagnostic.get('status')!='failed':raise ValidationError('仅为已有明确缺核失败的产品生成修复计划')
        if inspect_reference(product,include_metadata=True)['status']!='attributes_match':raise ValidationError('输入已变化，请重新导入和诊断')
        data=next(item['path'] for item in report['auxiliary'] if item['name']=='ISISDATA')
        tool=Path(report['selected_prefix'] or '')/'bin/campt'
        if not tool.is_file() or str(tool)!=diagnostic.get('tool_path') or data!=diagnostic.get('isisdata'):raise ValidationError('处理环境已变化，请重新运行中心点诊断')
        stat=tool.stat()
        if f'{stat.st_size}:{stat.st_mtime_ns}'!=diagnostic.get('tool_signature'):raise ValidationError('campt 已变化，请重新诊断')
        hint=missing_kernel_hint(diagnostic.get('error') or '',data)
        if not hint or not hint['supported']:raise ValidationError(hint['detail'] if hint else '未识别到可自动补充的 SPICE 缺项')
        missing=Path(data)/hint['relative_path']
        if missing.is_file() and missing.stat().st_size>0:raise ValidationError('诊断缺项现在已存在，请先重跑诊断，不重复下载')
        diagnostic_id=diagnostic.get('id') or diagnostic.get('checked_at')
        if not diagnostic_id:raise ValidationError('诊断记录缺少版本信息，请重新诊断')
        repair={'task_id':task_id,'product_id':product['id'],'path':product['path'],'size':product['size'],'mtime_ns':product['mtime_ns'],
                'diagnostic_id':diagnostic_id,'metadata_signature':product['metadata_signature'],
                'label_sha256':diagnostic['label_sha256'],'tool_signature':diagnostic['tool_signature'],'relative_missing':hint['relative_path']}
        return self.plan('prepare_'+hint['group'],repair=repair)

    def _directory(self,job_id):
        try:uuid.UUID(job_id)
        except (ValueError,TypeError,AttributeError):raise ValidationError("无效的补充记录")
        return self.root/"jobs"/job_id

    def start(self,job_id,*,require_existing=False):
        directory=self._directory(job_id)
        info=self.job(job_id)
        if info.get("retry_issue"):
            raise ValidationError(info["retry_issue"])
        plan=info["plan"]
        reuse=plan.get("reuse_environment") is True
        if require_existing and not reuse:
            raise ValidationError("原科研环境已变化，请重新核对补齐计划。")
        report=self.report()
        if report["fingerprint"]!=plan["fingerprint"]:raise ValidationError("检测结果已变化，请重新生成补充计划")
        if plan["kind"]=="setup":
            from .basic_setup import describe, matching_source
            matching_source(report,describe(report),plan)
        self.root.mkdir(parents=True,exist_ok=True);lock=(self.root/"prepare.lock").open("a")
        try:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:raise ValidationError("另一个补充任务正在运行")
            if (directory/"state.json").exists() and small_json(directory/"state.json").get('status') not in ('failed','interrupted'):
                raise ValidationError("此计划已执行或正在执行")
            free = shutil.disk_usage(self.root).free
            if free < plan["minimum_free_bytes"]:
                raise DependencySpaceError(free, plan["minimum_free_bytes"])
            atomic_json(directory/"state.json",{"status":"queued","updated_at":now(),"reuse_environment":reuse})
            atomic_json(self.root/"active.json",{"id":job_id})
            with (directory/"prepare.log").open("ab") as log:
                process=subprocess.Popen([sys.executable,"-m","planetary_workbench.dependencies","--data-dir",str(self.data_dir),"--job-id",job_id,"--lock-fd",str(lock.fileno())],
                    cwd=Path(__file__).resolve().parents[1],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True,close_fds=True,pass_fds=(lock.fileno(),))
            threading.Thread(target=process.wait,daemon=True,name="dependency-reaper").start()
        except OSError as exc:
            atomic_json(directory/"state.json",{"status":"failed","error":str(exc),"updated_at":now()});raise ValidationError(str(exc))
        finally:lock.close()
        return self.job(job_id)

    def job(self,job_id):
        directory=self._directory(job_id)
        try:plan=small_json(directory/"plan.json")
        except FileNotFoundError:raise KeyError("补充记录不存在")
        try:state=small_json(directory/"state.json")
        except FileNotFoundError:state={"status":"planned"}
        log=directory/"prepare.log";text=""
        if log.is_file():
            with log.open("rb") as stream:stream.seek(max(0,log.stat().st_size-32768));text=stream.read(32768).decode(errors="replace")
        if state.get("status") in ("queued","running"):
            with (self.root/"prepare.lock").open("a") as lock:
                try:
                    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    state.update(status="interrupted",error="补充进程已退出；保留目录和日志，可重试此计划",updated_at=now())
                    atomic_json(directory/"state.json",state)
                except BlockingIOError:pass
        if state.get("status") in ("failed","interrupted") and plan.get("kind")=="setup" and plan.get("install"):
            from .basic_setup import describe, retry_plan
            report=self.report()
            try:
                plan=retry_plan(report,describe(report),directory,plan) or plan
            except ValidationError as exc:
                return {"plan":plan,"state":state,"log":text,"retry_issue":str(exc)}
        return {"plan":plan,"state":state,"log":text}

    def active(self):
        try:return self.job(small_json(self.root/"active.json")["id"])
        except (OSError,ValueError,KeyError):return None

    def _solver(self):
        for candidate in [Path.home()/d/"bin"/"conda" for d in ("miniconda3","miniforge3","anaconda3")]:
            if candidate.is_file() and os.access(candidate,os.X_OK):return str(candidate),"conda"
        candidate=shutil.which("conda")
        if candidate:return candidate,"conda"
        executable=self.root/"manager"/"micromamba"
        if not executable.is_file() or not os.access(executable,os.X_OK):
            executable.parent.mkdir(parents=True,exist_ok=True);archive=executable.parent/"micromamba.tar.bz2"
            with urllib.request.urlopen(MAMBA_URL,timeout=30) as response,archive.open("wb") as stream:
                total=0
                while chunk:=response.read(131072):
                    total+=len(chunk)
                    if total>16*1024**2:raise ValidationError("包管理器下载超出上限")
                    stream.write(chunk)
            with archive.open("rb") as stream:checksum=hashlib.file_digest(stream,"sha256").hexdigest()
            if checksum!=MAMBA_SHA:raise ValidationError("包管理器校验失败，未执行安装")
            with tarfile.open(archive,"r:bz2") as package:
                member=package.getmember("bin/micromamba")
                if not member.isfile() or member.size>32*1024**2:raise ValidationError("包管理器归档内容无效")
                with package.extractfile(member) as source,executable.open("wb") as target:shutil.copyfileobj(source,target)
            executable.chmod(0o755)
        return str(executable),"micromamba"

    def install_software(self, directory, destination):
        solver,kind=self._solver()
        env=os.environ.copy()
        env.update(CONDA_CHANNEL_PRIORITY="flexible",CONDA_PKGS_DIRS=str(self.root/"packages"),
                   MAMBA_ROOT_PREFIX=str(self.root/"mamba-root"))
        command='install' if (destination/'conda-meta'/'history').is_file() else 'create'
        arguments=[solver]+(["--no-rc"] if kind=="micromamba" else [])+[command,"-y","--prefix",str(destination),"--override-channels"]
        for channel in CHANNELS:
            arguments.extend(["-c",channel])
        arguments.extend(["stereo-pipeline=3.7.0","isis=10.0.0=asp*","gdal","numpy","py-opencv","rclone","cspice"])
        subprocess.run(arguments,cwd=directory,env=env,check=True)

    def execute(self,job_id,lock_fd):
        directory=self._directory(job_id);plan=small_json(directory/"plan.json")
        with os.fdopen(lock_fd,"a"):
            try:
                state_file=directory/"state.json"
                if plan["kind"]=="setup" and state_file.exists() and small_json(state_file).get("reuse_environment"):
                    plan=dict(plan,reuse_environment=True)
                atomic_json(state_file,{"status":"running","updated_at":now()})
                destination=Path(plan["destination"]).resolve()
                self.tool_bins=tuple(plan.get("tool_bins", self.tool_bins))
                if plan["kind"]=="setup":
                    from .basic_setup import execute
                    if destination != directory or directory.is_symlink():
                        raise ValidationError("补充目录与计划不符")
                    return execute(self, directory, plan)
                expected=directory/("environment" if plan["kind"]=="install_software" else "isisdata")
                if destination!=expected.resolve() or not destination.is_relative_to(directory.resolve()):raise ValidationError("补充目录与计划不符，已停止")
                if self.report()["fingerprint"]!=plan["fingerprint"]:raise ValidationError("执行前环境已变化，未修改配置")
                repair=plan.get('repair')
                if repair:
                    from .camera_diagnostic import missing_kernel_hint
                    relative=Path(repair['relative_missing'])
                    if relative.is_absolute() or '..' in relative.parts or len(relative.parts)<4 or relative.parts[0]!=('base' if plan['kind']=='prepare_base' else 'kplo'):
                        raise ValidationError('任务修复缺项路径无效')
                    hint=missing_kernel_hint(f"Spice file does not exist [{Path(plan['previous_data'])/relative}]",plan['previous_data'])
                    if not hint or not hint['supported']:raise ValidationError('任务修复来源不在受支持的辅助数据组内')
                print(now(),plan["title"],"目标",str(destination),flush=True)
                if plan["kind"]=="install_software":
                    self.install_software(directory,destination)
                    check=probe(self.data_dir,profile={"prefix":str(destination),"isisdata":plan["previous_data"]})
                    if any(not item["path"] for item in check["tools"]) or any(not item['present'] for item in check['support_tools']) or not check['data_configuration']['present']:raise ValidationError("安装后仍缺少工具或数据来源配置，未切换配置")
                    profile={"prefix":str(destination),"isisdata":plan["previous_data"]}
                else:
                    destination.mkdir(exist_ok=True);group="base" if plan["kind"]=="prepare_base" else "kplo"
                    old=Path(plan["previous_data"]) if plan["previous_data"] else None
                    from .isis_download import prepare_overlay,remote_size,download
                    relative_file=None
                    if repair:
                        prepare_overlay(old,destination,repair['relative_missing'])
                        relative_file=Path(repair['relative_missing']).relative_to(group).as_posix()
                    elif old and old.is_dir():
                        entries=list(old.iterdir())
                        if len(entries)>512:raise ValidationError('原辅助数据根目录项过多，未自动建立隔离链接')
                        for entry in entries:
                            shared=destination/entry.name
                            if entry.name!=group and not shared.exists() and not shared.is_symlink():shared.symlink_to(entry.resolve(),target_is_directory=entry.is_dir())
                    prefix=Path(plan["prefix"]);env=child_environment(prefix,destination)
                    required=remote_size(prefix,group,directory,env,relative_file)
                    print(now(),'远程数据体积',required,'字节',flush=True)
                    reserve=64*1024**2 if repair else 1024**3
                    if shutil.disk_usage(directory).free<required*1.1+reserve:raise ValidationError('磁盘不足以容纳所需数据，未开始下载')
                    download(prefix,group,destination,directory,env,relative_file)
                    if base_data_status(destination)["status"]!="present_basic":raise ValidationError("下载后仍未发现基础关键文件，未切换数据目录")
                    if group=="kplo" and not (destination/"kplo"/"kernels").is_dir():raise ValidationError("未发现 kplo 数据，未切换配置")
                    if repair:
                        needed=(destination/repair['relative_missing']).resolve()
                        if not needed.is_relative_to(destination.resolve()) or not needed.is_file() or needed.stat().st_size==0:
                            raise ValidationError('任务所需的具体缺核仍不存在，未切换配置；不自动用其他版本替代')
                        if needed.stat().st_size!=required:raise ValidationError('下载缺核体积与远端记录不符，未切换原配置')
                        with needed.open('rb') as stream:checksum=hashlib.file_digest(stream,'sha256').hexdigest()
                        atomic_json(directory/'kernel_source.json',{'relative_path':repair['relative_missing'],'bytes':required,'sha256':checksum,'downloaded_at':now(),'checksum_scope':'本地内容摘要，未冒充发布者校验签名'})
                        info=Path(repair['path']).stat()
                        if (info.st_size,info.st_mtime_ns)!=(repair['size'],repair['mtime_ns']):raise ValidationError('任务 CUB 已变化，未继续相机验证')
                        from .camera_diagnostic import diagnose
                        from .diagnostics import diagnostic_slot
                        print(now(),'缺核文件已准备，等待独立中心点验证',flush=True)
                        with diagnostic_slot(self.data_dir,timeout=30) as fd:
                            camera=diagnose(repair['path'],plan['prefix'],str(destination),lock_fd=fd)
                        atomic_json(directory/'camera_verification.json',camera)
                        if camera['status']!='passed_single_point' or camera['label_sha256']!=repair['label_sha256'] or camera['tool_signature']!=repair['tool_signature']:
                            raise ValidationError('补充后中心点验证未通过或输入/工具变化，未切换原配置：'+str(camera.get('error') or '诊断签名不一致'))
                    profile={"prefix":plan["prefix"],"isisdata":str(destination)}
                verified=self.verify(profile,persist=False)
                if any(item["runtime_status"]!="passed" for item in verified["tools"]):raise ValidationError("启动验证未通过，未切换原配置；暂存目录和日志保留")
                if plan["kind"]=="install_software" and (verified.get("validation") or {}).get("science_status")=="failed":
                    raise ValidationError("科研 Python 启动验证未通过，未切换原配置；暂存目录和日志保留")
                if repair:
                    original=Path(plan['previous_data'])/repair['relative_missing']
                    if original.is_file() and original.stat().st_size>0:raise ValidationError('原缺项已被其他操作补齐，未切换目录；请重跑原环境诊断')
                self.configure(profile,expected_fingerprint=plan['fingerprint'])
                from .basic_setup import save_validation
                warning=save_validation(self,verified["validation"])
                if repair:
                    from .store import TaskStore
                    from .catalog import Catalog
                    try:Catalog(TaskStore(self.data_dir)).publish_camera_repair(repair,camera,self.report())
                    except (ValidationError,KeyError) as exc:
                        warning=" · ".join(filter(None,(warning,str(exc))))
                        print(now(),warning,flush=True)
                atomic_json(directory/"state.json",{"status":"completed","updated_at":now(),"warning":warning,
                    "notice":"缺核补充及中心点复验完成；不代表完整时间覆盖或科学质量通过" if repair else "补充及工具启动验证完成；任务的相机、时间覆盖和科学质量仍待核验"})
                return 0
            except Exception as exc:
                if isinstance(exc,BlockingIOError):
                    exc=ValidationError("另一个任务正在准备或使用辅助数据，请稍后重试")
                print(now(),"补充失败",str(exc),flush=True)
                atomic_json(directory/"state.json",{"status":"failed","error":str(exc),"updated_at":now()});return 1


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--data-dir",required=True);parser.add_argument("--job-id",required=True);parser.add_argument("--lock-fd",required=True,type=int)
    args=parser.parse_args();return DependencyManager(args.data_dir).execute(args.job_id,args.lock_fd)


if __name__=="__main__":raise SystemExit(main())
