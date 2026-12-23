"""Native-camera interface for the scalar-height experiment and its replay."""
from pathlib import Path
import subprocess


LIBS=("AspIsisIO","AspCamera","VwCamera","VwCartography","VwMath","VwCore","isis","core",
      "Qt6Core","ceres","glog","gflags")


def describe(env):
    from . import camera_native as native
    from .archive_files import attrs
    from .domain import ValidationError
    from .production import digest
    runtime=native.describe_runtime(env,("getsn","python"))
    prefix=Path(runtime["prefix"])
    files=[prefix/"include/asp/IsisIO/IsisCameraModel.h",prefix/"include/vw/Camera/CameraModel.h",
           *(prefix/"lib"/f"lib{k}.so" for k in LIBS)]
    absent=[p.name for p in files if not p.is_file()]
    if absent:
        raise ValidationError("月固平移求解需要带开发库的 ASP 与 ISIS 环境，请到基础配置补齐 "+"、".join(absent))
    runtime["files"].extend(dict(path=str(p),attrs=attrs(p.stat())) for p in files)
    runtime["height_code"]={name:digest(Path(__file__).with_name(name)) for name in
                            ("height_camera.cpp","height_native.py","height_ground.py","height_solver.py","height_surface.py",
                             "height_solution.py","joint_diagnostics.py","joint_worker.py")}
    return runtime


def build(runtime):
    from .camera_native import INCLUDES
    root=runtime.prefix
    runtime.verify()
    runtime.run([runtime.config["compiler"],"-DGLOG_USE_GLOG_EXPORT","-DGLOG_USE_GFLAGS","-O2","-std=c++17","-fPIC",
             *["-I"+str(root/"include"/d) for d in (*INCLUDES,"csm")],str(Path(__file__).with_name("height_camera.cpp")),
             "-L"+str(root/"lib"),"-Wl,-rpath,"+str(root/"lib"),*["-l"+name for name in LIBS],
             "-o",str(runtime.work/"height_camera")],"build-height",timeout=240)


class Cameras:
    """Bounded batches on the worker's process group. No arbitrary CLI parameters."""
    def __init__(self,bridge,names):
        self.bridge=bridge
        self.names=names

    def __enter__(self):
        self.child=subprocess.Popen([str(self.bridge),*self.names],stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE,text=True,encoding="ascii")
        if self.child.stdout.readline().strip()!="READY":
            self.__exit__(None,None,None)
            raise RuntimeError("无法载入推扫相机，请核实环境和底片")
        return self

    def __exit__(self,exc_type,exc,tb):
        try:
            self.child.stdin.close()
            if exc_type:
                self.child.terminate()
            self.child.wait(timeout=5)
        except (BrokenPipeError,subprocess.TimeoutExpired):
            self.child.kill()
            self.child.wait()
        finally:
            self.child.stdout.close()
        if not exc_type and self.child.returncode:
            raise RuntimeError("原相机接口异常退出")

    def _batch(self,mode,n,step,text):
        import numpy as np
        stream=self.child.stdin
        stream.write(f"{mode} {n} {step}\n"+text)
        stream.flush()
        width={"P":2,"D":8,"R":6,"B":6,"A":2,"W":0}[mode]
        out=np.empty((n,width))
        if width:
            for i in range(n):
                row=self.child.stdout.readline().strip()
                if row=="-":
                    out[i]=np.nan
                else:
                    fields=row.split()
                    if len(fields)!=width:
                        raise RuntimeError("相机回读不完整，请核实投影和相机数据")
                    out[i]=fields
        if self.child.stdout.readline().strip()!=".":
            raise RuntimeError("相机接口没有返回完整批次")
        return out

    def evaluate(self,mode,cameras,values,step=0):
        import numpy as np
        if len(cameras)!=len(values) or not np.isfinite(values).all():
            raise ValueError("部分投影点没有有效坐标")
        out=[]
        for start in range(0,len(values),2048):
            rows=list(zip(cameras[start:start+2048],values[start:start+2048]))
            data="".join(f"{i} {v[0]:.17g} {v[1]:.17g} {v[2] if len(v)>2 else 0:.17g}\n" for i,v in rows)
            out.append(self._batch(mode,len(rows),step,data))
        return np.vstack(out)

    def write(self,translations):
        data="".join(" ".join(format(x,".17g") for x in line)+"\n" for line in translations)
        self._batch("W",len(translations),0,data)
