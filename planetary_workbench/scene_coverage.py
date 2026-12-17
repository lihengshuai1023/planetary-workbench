"""一次性进程。CSPICE 核池为全局状态，不和工作台或其他任务共享。"""

import ctypes as c
import json
import os
import sys


class Window(c.Structure):
    # NAIF SpiceCel.h 中的 SpiceCell / SPICEDOUBLE_CELL。
    _fields_ = [
        ("dtype", c.c_int), ("length", c.c_int), ("size", c.c_int), ("card", c.c_int),
        ("isSet", c.c_int), ("adjust", c.c_int), ("init", c.c_int),
        ("base", c.c_void_p), ("data", c.c_void_p),
    ]


def check(lib):
    if lib.failed_c():
        text = c.create_string_buffer(512)
        lib.getmsg_c(b"SHORT", len(text), text)
        lib.reset_c()
        raise ValueError(text.value.decode("ascii", "replace"))


def coverage(library, payload):
    lib = c.CDLL(library)
    lib.erract_c(b"SET", 0, b"RETURN")
    lib.errprt_c(b"SET", 0, b"NONE")
    for path in payload["support"]:
        lib.furnsh_c(os.fsencode(path))
        check(lib)

    times = {}

    def et(utc):
        if utc not in times:
            value = c.c_double()
            lib.str2et_c(utc.encode("ascii"), c.byref(value))
            check(lib)
            times[utc] = value
        return times[utc]

    result = []
    size = 200_000
    for path, body, intervals in payload["requests"]:
        storage = (c.c_double * (size + 6))()
        base = c.addressof(storage)
        window = Window(1, 0, size, 0, 1, 0, 0, base, base + 6 * c.sizeof(c.c_double))
        try:
            if path.endswith(".bc"):
                # 使用可插值的连续区间，不允许用段的外包络跨越数据空洞。
                lib.ckcov_c(os.fsencode(path), body, 0, b"INTERVAL", c.c_double(0), b"TDB", c.byref(window))
            else:
                lib.spkcov_c(os.fsencode(path), body, c.byref(window))
            check(lib)
            values = []
            for start, stop in intervals:
                values.append(bool(lib.wnincd_c(et(start), et(stop), c.byref(window))))
                check(lib)
            result.append(values)
        except ValueError as exc:
            # 同一批其他候选仍可使用。
            result.append(str(exc))
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(coverage(sys.argv[1], json.load(sys.stdin))))
    except (ValueError, OSError, AttributeError) as error:
        sys.exit(str(error)[:256])
