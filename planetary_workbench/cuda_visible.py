"""Map the process's restricted CUDA ordinals to UUIDs in an isolated probe."""
import ctypes as ct
import json
import uuid


def visible(driver):
    def checked(fn,*args):
        if fn(*args)!=0:
            raise RuntimeError("CUDA device enumeration failed")

    checked(driver.cuInit,0)
    count=ct.c_int()
    checked(driver.cuDeviceGetCount,ct.byref(count))
    if not 0<=count.value<=256:
        raise ValueError("invalid CUDA device count")
    result=[]
    for ordinal in range(count.value):
        device=ct.c_int()
        checked(driver.cuDeviceGet,ct.byref(device),ordinal)
        raw=ct.create_string_buffer(16)
        # The v2 call distinguishes MIG instances. Never silently substitute
        # an entire parent card for a restricted instance.
        checked(driver.cuDeviceGetUuid_v2,raw,device)
        result.append("GPU-"+str(uuid.UUID(bytes=raw.raw)))
    return result


if __name__=="__main__":
    print(json.dumps(visible(ct.CDLL("libcuda.so.1"))))
