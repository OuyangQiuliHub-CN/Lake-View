# -*- coding: utf-8 -*-
"""QA 最小复现脚本（PyQt6 对照版）——由 software-engineer 提供、software-qa-engineer 落盘。

用途：真实机器上与 PyQt5 版对照（本沙箱基线：PyQt6 rc=0 正常）。
"""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"   # 真实机器贴近用户场景可注释掉此行跑 normal 模式
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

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
