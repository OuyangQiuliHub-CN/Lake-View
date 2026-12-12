# -*- coding: utf-8 -*-
"""QA 最小复现脚本（PyQt5 版）——由 software-engineer 提供、software-qa-engineer 落盘。

用途：在真实 Win10/11 机器上复测 QMessageBox.show() 是否 AV。
判定：rc=0 → 本沙箱伪象坐实（C 版崩溃非用户可见，现有修复保留）；
      rc=139 → 通知 engineer 换自定义 QWidget 提示条。
"""
import os, sys
# os.environ["QT_QPA_PLATFORM"] = "offscreen"   # 真实机器贴近用户场景可注释掉此行跑 normal 模式
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import QApplication, QMessageBox

app = QApplication(sys.argv)
print("app ok", flush=True)

def show_box():
    box = QMessageBox()
    box.setWindowTitle("t")
    box.setText("hello")
    print("showing box...", flush=True)
    box.show()
    print("box shown ok", flush=True)
    QTimer.singleShot(1500, app.quit)

QTimer.singleShot(300, show_box)
QTimer.singleShot(6000, app.quit)
sys.exit(app.exec())
