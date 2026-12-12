# -*- coding: utf-8 -*-
"""图片解码统一入口：Qt 原生优先，HEIF/HEIC/AVIF 回退 Pillow + pillow-heif。

为什么需要这个模块
------------------
``QImage`` / ``QPixmap`` 原生**不支持** HEIC/HEIF（iPhone 默认格式），Qt 也没有
对应 imageformats 插件。Windows 上要显示 iPhone 照片只能靠 Pillow +
``pillow_heif``（后者把 libheif 的解码器注册进 Pillow）。

设计约束
--------
* **绝不抛异常**：任何失败（缺库、坏文件、超时）都返回空 ``QImage``，调用方用
  ``isNull()`` 判断后走既有占位图逻辑；
* ``register_heif_opener()`` 只调用一次（模块级 flag），失败只 print 一次；
* Pillow → QImage 必须 ``.copy()``：``QImage(buffer, ...)`` 不拥有 buffer 所有权，
  ``img.tobytes()`` 的 bytes 一旦被 GC 回收，QImage 就会花屏/崩溃。
"""

from __future__ import annotations

import os
from typing import Optional

from gui._qt_compat import QImage, QPixmap

# 需要 Pillow 回退的扩展名（Qt 原生都不认）
HEIF_EXTS = (".heic", ".heif", ".avif")

# register_heif_opener() 只做一次；两个 flag 分开记，便于诊断「导入失败」与
# 「注册失败」两种不同原因。
_PILLOW_HEIF_READY: Optional[bool] = None   # None = 还没试过
_PILLOW_WARNED = False


def is_heif(path: object) -> bool:
    """判断路径是否为需要 Pillow 解码的 HEIF 系格式。

    Args:
        path: 文件路径（可带任意大小写后缀）。

    Returns:
        bool: 后缀属于 ``HEIF_EXTS`` 时返回 True。
    """
    try:
        return os.path.splitext(str(path or ""))[1].lower() in HEIF_EXTS
    except Exception:  # noqa: BLE001 - 绝不因为判断后缀而抛
        return False


def pillow_heif_available() -> bool:
    """是否已成功启用 Pillow 的 HEIF 解码器（供设置页/诊断显示）。"""
    return _ensure_pillow_heif()


def _warn_once(message: str) -> None:
    """只打印一次同一类失败，避免批量打开照片时刷屏。"""
    global _PILLOW_WARNED
    if not _PILLOW_WARNED:
        _PILLOW_WARNED = True
        print("[image_decode] %s" % message)


def _ensure_pillow_heif() -> bool:
    """惰性导入 Pillow 并注册 HEIF opener（幂等，失败只 warn 一次）。"""
    global _PILLOW_HEIF_READY
    if _PILLOW_HEIF_READY is not None:
        return bool(_PILLOW_HEIF_READY)
    try:
        import pillow_heif  # type: ignore
    except Exception as exc:  # noqa: BLE001
        _warn_once("无法导入 pillow_heif，HEIC/HEIF 图片将显示占位图: %r" % (exc,))
        _PILLOW_HEIF_READY = False
        return False
    try:
        pillow_heif.register_heif_opener()
        _PILLOW_HEIF_READY = True
    except Exception as exc:  # noqa: BLE001
        _warn_once("pillow_heif.register_heif_opener() 失败: %r" % (exc,))
        _PILLOW_HEIF_READY = False
    return bool(_PILLOW_HEIF_READY)


def _rgba_format():
    """返回 RGBA8888 的 QImage.Format 枚举（Qt6 / Qt5 兼容）。"""
    holder = getattr(QImage, "Format", QImage)   # Qt6 是嵌套枚举
    return getattr(holder, "Format_RGBA8888", None)


def _load_with_pillow(path: str) -> QImage:
    """用 Pillow(+pillow_heif) 解码并转成 QImage（失败返回空 QImage）。"""
    if not _ensure_pillow_heif():
        return QImage()
    try:
        from PIL import Image  # type: ignore
    except Exception as exc:  # noqa: BLE001
        _warn_once("无法导入 PIL，HEIC/HEIF 图片将显示占位图: %r" % (exc,))
        return QImage()
    try:
        with Image.open(path) as pil_image:
            pil_image.load()
            # 统一转 RGBA：支持透明通道（iPhone HEIC 可能有 alpha），
            # 也让 bytesPerLine = width * 4 固定可算。
            rgba = pil_image.convert("RGBA")
            width, height = rgba.size
            if width <= 0 or height <= 0:
                return QImage()
            data = rgba.tobytes()
            fmt = _rgba_format()
            if fmt is None:
                # 极端环境没有 RGBA8888（Qt5 < 5.5）：退回 ARGB32 的 fromData
                return QImage.fromData(data)
            image = QImage(data, width, height, width * 4, fmt)
            # ⚠️ 必须 copy()：QImage 构造不接管 buffer，data 被回收后就是花屏
            return image.copy()
    except Exception as exc:  # noqa: BLE001 - 坏文件/不支持的压缩一律吞掉
        _warn_once("Pillow 解码失败（%s）: %r" % (os.path.basename(path), exc))
        return QImage()


def load_qimage(path: object) -> QImage:
    """按路径加载 QImage：Qt 原生优先，HEIF 系回退 Pillow。

    Args:
        path: 图片文件路径。

    Returns:
        QImage: 成功时非空；任何失败返回空 ``QImage()``（调用方据此显示占位图）。
    """
    text = str(path or "")
    if not text:
        return QImage()
    try:
        if not os.path.exists(text):
            return QImage()
    except Exception:  # noqa: BLE001
        return QImage()
    image = QImage()
    try:
        if image.load(text):
            return image
    except Exception:  # noqa: BLE001
        pass
    if is_heif(text):
        return _load_with_pillow(text)
    return QImage()


def load_qpixmap(path: object) -> QPixmap:
    """按路径加载 QPixmap（内部走 :func:`load_qimage`，含 HEIF 回退）。

    Args:
        path: 图片文件路径。

    Returns:
        QPixmap: 失败返回空 ``QPixmap()``。
    """
    image = load_qimage(path)
    if image.isNull():
        return QPixmap()
    try:
        return QPixmap.fromImage(image)
    except Exception:  # noqa: BLE001
        return QPixmap()


def reset_caches() -> None:
    """重置模块级 flag（仅供测试模拟「缺库」场景）。"""
    global _PILLOW_HEIF_READY, _PILLOW_WARNED
    _PILLOW_HEIF_READY = None
    _PILLOW_WARNED = False
