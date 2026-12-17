"""跨窗口串行化外部头部/单点诊断；子进程继承锁，窗口退出也不会并发启动。"""
import fcntl
import time
from contextlib import contextmanager
from functools import wraps

from .domain import ValidationError


@contextmanager
def diagnostic_slot(data_dir,timeout=0):
    root=data_dir/'diagnostics';root.mkdir(parents=True,exist_ok=True)
    with (root/'check.lock').open('a') as lock:
        deadline=time.monotonic()+timeout
        while True:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);break
            except BlockingIOError:
                if time.monotonic()>=deadline:raise ValidationError('已有栅格/相机诊断正在运行，请稍后重试')
                time.sleep(.2)
        yield lock.fileno()


def serialized_diagnostic(method):
    @wraps(method)
    def run(self,*args,**kwargs):
        with diagnostic_slot(self.store.data_dir) as fd:return method(self,*args,_diagnostic_fd=fd,**kwargs)
    return run
