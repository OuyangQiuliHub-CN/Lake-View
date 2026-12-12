# -*- coding: utf-8 -*-
"""开始页「最近打开」缩略图磁盘缓存（纯标准库 + PyQt，无第三方重依赖）。

设计要点
--------
* 缓存目录优先取 ``QStandardPaths.CacheLocation`` 下的 ``LakeView/thumbnails``；
  该位置不可用时回退到 ``tempfile.gettempdir()/lakeview_thumbs``（如某些受限环境）。
* 缓存键 = 文件**绝对路径** + **mtime**：同一文件内容改了（mtime 变）即视为失效，
  重新生成；文件被删除则 ``get_thumbnail`` 直接返回 ``None``，绝不抛异常。
* 所有对外函数都包在 ``try/except`` 内：任何磁盘 / Qt 异常都被吞掉并记录到
  启动日志（``utils.boot_log.write_log``），**绝不**向 ``stdout`` 打印——
  缩略图子进程的 ``stdout`` 是 JSON 协议通道，写任何东西都会破坏协议。
* 仅存 PNG（无损、跨平台、Qt 原生可读），并额外写一个 ``.meta`` 边车记录
  原始路径与 mtime，便于人工排查缓存归属（不影响命中逻辑，命中只看 PNG 文件名）。

线程模型
--------
* 本模块的 ``get_thumbnail`` 返回 ``QPixmap``，因此**只能在 GUI 线程调用**
  （Qt6 要求 ``QPixmap`` 仅能在 GUI 线程构造）。
* ``save_thumbnail`` 接收 ``QImage``（可在任意线程构造）并只做「写文件」，
  不含任何 GUI 对象的创建，可在后台线程安全调用。
"""

import os
import sys
import hashlib
import tempfile
from typing import Optional

from gui._qt_compat import (
    QImage, QPixmap, QPainter, Qt, QStandardPaths,
)

# 缩略图统一尺寸（与开始页卡片可视区一致，避免二次缩放变形）
THUMB_W = 150
THUMB_H = 200

# 缓存子目录名（在 CacheLocation / tempdir 之下）
_CACHE_SUBDIR = os.path.join("LakeView", "thumbnails")
_FALLBACK_SUBDIR = "lakeview_thumbs"

# 跨版本枚举 / 格式兼容
try:
    FMT_RGBA = QImage.Format.Format_RGBA8888
except AttributeError:  # PyQt5
    FMT_RGBA = QImage.Format_RGBA8888

try:
    _KEEP_ASPECT = Qt.AspectRatioMode.KeepAspectRatio
except AttributeError:
    _KEEP_ASPECT = Qt.KeepAspectRatio
try:
    _SMOOTH = Qt.TransformationMode.SmoothTransformation
except AttributeError:
    _SMOOTH = Qt.SmoothTransformation
try:
    _TRANSPARENT = Qt.GlobalColor.transparent
except AttributeError:
    _TRANSPARENT = Qt.transparent


def log(message: str) -> None:
    """写日志（不直接用 print：windowed 模式下 stdout 可能为 None）。"""
    try:
        from utils.boot_log import write_log
        write_log("[thumb_cache] %s" % message)
    except Exception:
        pass


# 兼容旧调用名（模块内与调用方都可能用到）
_log = log


def _cache_location() -> str:
    """返回 QStandardPaths.CacheLocation 字符串（失败返回空串）。"""
    try:
        # PyQt6: QStandardPaths.StandardLocation.CacheLocation
        # PyQt5: QStandardPaths.CacheLocation
        loc_enum = getattr(QStandardPaths, "StandardLocation", None)
        if loc_enum is not None and hasattr(loc_enum, "CacheLocation"):
            value = loc_enum.CacheLocation
        else:
            value = getattr(QStandardPaths, "CacheLocation", None)
        if value is None:
            return ""
        location = QStandardPaths.writableLocation(value)
        return location or ""
    except Exception:
        return ""


def _base_cache_dir() -> str:
    """返回缩略图缓存根目录（优先 CacheLocation，回退 tempdir）。"""
    try:
        loc = _cache_location()
        if loc:
            return os.path.join(loc, _CACHE_SUBDIR)
    except Exception:
        pass
    return os.path.join(tempfile.gettempdir(), _FALLBACK_SUBDIR)


def _ensure_cache_dir() -> Optional[str]:
    """创建并返回缓存目录；失败返回 None。"""
    directory = _base_cache_dir()
    try:
        os.makedirs(directory, exist_ok=True)
        return directory
    except Exception as exc:
        log("创建缩略图缓存目录失败: %s" % exc)
        return None


def _file_stat(file_path: str):
    """返回 (abspath, mtime) 或 None（文件不存在 / 不可访问）。"""
    try:
        abspath = os.path.abspath(file_path)
        mtime = os.path.getmtime(abspath)
        return abspath, mtime
    except Exception:
        return None


def _cache_base(abspath: str, mtime: float) -> str:
    """把 (绝对路径, mtime) 映射成稳定的缓存文件名（不含扩展名）。"""
    key = "%s|%s" % (abspath, mtime)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def letterbox(source: QImage, width: int, height: int) -> QImage:
    """把源位图等比缩放后居中贴到 ``width×height`` 的透明画布（信箱式留边）。

    保持纵横比，不拉伸变形；源为空或尺寸非法时返回纯透明画布。
    """
    out = QImage(width, height, FMT_RGBA)
    out.fill(_TRANSPARENT)
    if source is None or source.isNull():
        return out
    sw, sh = source.width(), source.height()
    if sw <= 0 or sh <= 0:
        return out
    scale = min(width / sw, height / sh)
    if scale <= 0:
        return out
    nw = max(1, int(sw * scale))
    nh = max(1, int(sh * scale))
    scaled = source.scaled(nw, nh, _KEEP_ASPECT, _SMOOTH)
    x = (width - scaled.width()) // 2
    y = (height - scaled.height()) // 2
    painter = QPainter(out)
    try:
        painter.drawImage(x, y, scaled)
    finally:
        painter.end()
    return out


def save_thumbnail(file_path: str, qimage: QImage) -> bool:
    """把给定 ``QImage`` 缩放后作为缩略图写入磁盘缓存。

    Args:
        file_path: 原始文件（用于算缓存键：绝对路径 + mtime）。
        qimage: 内容位图（PDF 首页 / 图片本体等），会被 letterbox 到
            ``THUMB_W×THUMB_H``。

    Returns:
        bool: 是否成功写入。任何异常都吞掉并记日志，绝不抛出。
    """
    stat = _file_stat(file_path)
    if stat is None:
        return False
    abspath, mtime = stat
    if qimage is None or qimage.isNull():
        return False
    cache_dir = _ensure_cache_dir()
    if cache_dir is None:
        return False
    base = _cache_base(abspath, mtime)
    png_path = os.path.join(cache_dir, base + ".png")
    meta_path = os.path.join(cache_dir, base + ".meta")
    try:
        out = letterbox(qimage, THUMB_W, THUMB_H)
        ok = out.save(png_path, "PNG")
        if ok:
            try:
                with open(meta_path, "w", encoding="utf-8") as fh:
                    fh.write("%s\n%s\n" % (abspath, mtime))
            except Exception:
                # 边车仅用于排查，写失败不影响命中逻辑
                pass
        return ok
    except Exception as exc:
        log("保存缩略图失败: %s" % exc)
        return False


def get_thumbnail(file_path: str) -> Optional[QPixmap]:
    """从磁盘缓存读取缩略图（按绝对路径 + mtime 命中）。

    命中返回 ``QPixmap``（尺寸即 ``THUMB_W×THUMB_H``）；未命中 / 文件不存在 /
    任何异常均返回 ``None``。本函数构造 ``QPixmap``，**仅能在 GUI 线程调用**。
    """
    stat = _file_stat(file_path)
    if stat is None:
        return None
    abspath, mtime = stat
    cache_dir = _base_cache_dir()
    if not cache_dir:
        return None
    png_path = os.path.join(cache_dir, _cache_base(abspath, mtime) + ".png")
    if not os.path.exists(png_path):
        return None
    try:
        pixmap = QPixmap()
        if pixmap.load(png_path):
            return pixmap
    except Exception as exc:
        log("读取缩略图失败: %s" % exc)
    return None
