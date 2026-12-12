#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
嵌入式资源模块
所有图片资源从项目根目录加载
"""

import base64
import os
import sys


def _get_resource_path(relative_path):
    """
    获取资源的绝对路径，支持开发环境和打包后的环境
    :param relative_path: 相对于项目根目录的路径
    :return: 绝对路径
    """
    if getattr(sys, 'frozen', False):
        # 打包后的环境
        # 首先尝试从 exe 所在目录查找
        application_path = os.path.dirname(sys.executable)
        full_path = os.path.join(application_path, relative_path)
        
        # 如果不存在，尝试从 _internal 目录查找
        if not os.path.exists(full_path):
            internal_path = os.path.join(application_path, '_internal', relative_path)
            if os.path.exists(internal_path):
                return internal_path
        
        return full_path
    else:
        # 开发环境
        application_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    
    return os.path.join(application_path, relative_path)


# ── 图标文件路径 ─────────────────────────────────────────────
def _get_icon_path(icon_name):
    """获取图标文件的绝对路径（图标位于项目根目录）"""
    # 现在直接使用传入的图标名称，不再转换为imageres_8.ico
    return _get_resource_path(icon_name)


# ── APP 图标 (内嵌资源) ────────────────────────────────────
def get_app_icon_data():
    """获取 APP 图标的原始数据（使用内嵌资源）"""
    try:
        from utils.embedded_icons import get_app_icon_data as get_embedded_icon
        data = get_embedded_icon()
        if data:
            return data
        
        # 回退到文件加载
        icon_path = _get_icon_path("view_icon.ico")
        if os.path.exists(icon_path):
            with open(icon_path, 'rb') as f:
                return f.read()
        return None
    except Exception as e:
        print("加载 APP 图标失败:", e)
        return None


# ── 崩溃窗口图标 (stop_icon.png) ────────────────────────────
def get_crash_icon_data():
    """获取崩溃图标的原始数据"""
    try:
        icon_path = _get_icon_path("stop_icon.png")
        if os.path.exists(icon_path):
            with open(icon_path, 'rb') as f:
                return f.read()
        return None
    except Exception as e:
        print("加载崩溃图标失败:", e)
        return None


# ── 错误窗口图标 (error_icon.png) ───────────────────────────
def get_error_icon_data():
    """获取错误图标的原始数据"""
    try:
        icon_path = _get_icon_path("error_icon.png")
        if os.path.exists(icon_path):
            with open(icon_path, 'rb') as f:
                return f.read()
        return None
    except Exception as e:
        print("加载错误图标失败:", e)
        return None


# ── 设置窗口图标 ───────────────────────────────────────────
def set_window_icon(window, icon_type="app"):
    """
    为窗口设置图标 (支持 PyQt6)
    :param window: PyQt6 窗口对象
    :param icon_type: "app", "crash", "error"
    :return: 是否成功
    """
    try:
        from gui._qt_compat import QIcon, QPixmap, QImage
        from gui._qt_compat import QByteArray
        
        # 首先尝试直接从文件路径加载图标
        if icon_type == "app":
            icon_path = _get_icon_path("view_icon.ico")
        elif icon_type == "crash":
            icon_path = _get_icon_path("stop_icon.png")
        elif icon_type == "error":
            icon_path = _get_icon_path("error_icon.png")
        else:
            icon_path = _get_icon_path("view_icon.ico")
        
        if os.path.exists(icon_path):
            # 使用QIcon直接从文件加载
            icon = QIcon(icon_path)
            if not icon.isNull():
                window.setWindowIcon(icon)
                
                # 为了确保任务栏图标也正确显示，额外设置窗口图标
                if hasattr(window, 'setWindowIcon'):
                    window.setWindowIcon(icon)
                
                return True
        
        # 回退到从数据加载
        if icon_type == "app":
            data = get_app_icon_data()
        elif icon_type == "crash":
            data = get_crash_icon_data()
        elif icon_type == "error":
            data = get_error_icon_data()
        else:
            data = get_app_icon_data()
        
        if data:
            pixmap = QPixmap()
            pixmap.loadFromData(QByteArray(data))
            
            icon = QIcon(pixmap)
            window.setWindowIcon(icon)
            
            # 在Windows系统上，额外确保任务栏图标正确显示
            if sys.platform == 'win32':
                try:
                    import ctypes
                    myappid = 'lakeview.viewer.1'
                    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
                except AttributeError:
                    pass
            
            window._icon_data = data  # 保持引用
            return True
        
        return False
    except Exception as e:
        print("设置图标失败:", e)
        import traceback
        print(traceback.format_exc())
        return False


def get_qt_icon(icon_type="app"):
    """获取 PyQt6 的 QIcon 对象"""
    try:
        if icon_type == "app":
            data = get_app_icon_data()
        elif icon_type == "crash":
            data = get_crash_icon_data()
        elif icon_type == "error":
            data = get_error_icon_data()
        else:
            data = get_app_icon_data()
        
        if data:
            from gui._qt_compat import QPixmap, QIcon
            from gui._qt_compat import QByteArray
            
            pixmap = QPixmap()
            pixmap.loadFromData(QByteArray(data))
            
            return QIcon(pixmap)
        
        return None
    except Exception as e:
        print("获取图标对象失败:", e)
        return None
