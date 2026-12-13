#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os

MAJOR_VERSION = "26H13"
VERSION = "1.8.1"


def _frozen_build():
    """获取打包时冻结的 build 号。

    build.py 打包前会把构建时刻的时间戳写入 ``utils/_build_stamp.py``，
    M / C 两个版本共用同一个时间戳；这里优先读取该冻结值。
    源码直跑（无冻结文件）时回退用本文件的修改时间——同样保持稳定，
    绝不跟随计算机当前时间（否则关于页每次启动都变）。
    """
    try:
        from utils import _build_stamp
        return _build_stamp.BUILD
    except Exception:
        pass
    try:
        import datetime
        mtime = os.path.getmtime(__file__)
        return "build" + datetime.datetime.fromtimestamp(mtime).strftime("%Y%m%d%H%M%S")
    except Exception:
        return "build-unknown"


# build号：打包时冻结，格式 buildYYYYMMDDHHMMSS
BUILD = _frozen_build()

VERSION_STRING = f"版本 {VERSION} {BUILD}"
FULL_VERSION_STRING = f"{VERSION_STRING} ({MAJOR_VERSION})"
