#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
配置管理模块
处理应用程序的配置保存和读取
"""

import os
import json
from datetime import datetime
from typing import Dict, Any, Optional

class AppConfig:
    """应用程序配置管理"""

    # ── 放映（PPT 式全屏放映）相关配置 ──
    DEFAULT_SLIDESHOW_INTERVAL = 6        # 自动翻页间隔默认值（秒）
    MIN_SLIDESHOW_INTERVAL = 1            # 自动翻页间隔下限（秒）
    MAX_SLIDESHOW_INTERVAL = 3600         # 自动翻页间隔上限（秒，1 小时）

    def __init__(self):
        self.config_dir = os.path.join(os.path.expanduser("~"), ".lake_view")
        self.config_file = os.path.join(self.config_dir, "config.json")
        self._config = self._load_config()

    @staticmethod
    def default_settings() -> Dict[str, Any]:
        """返回全量默认配置（新增键时只需改这一处，加载与重置共用）。"""
        return {
            "slideshow_auto_advance": False,  # 放映时是否自动翻页（默认关闭）
            "slideshow_interval": AppConfig.DEFAULT_SLIDESHOW_INTERVAL,
            "slideshow_loop": False,          # 放映到末页后是否循环回首页
            "recent_files": [],               # 最近打开的文件（绝对路径，置顶为最新）
            # ── 设置对话框「通用」页 ──
            "auto_fit_on_resize": True,       # 窗口变化时自动调整页面大小
            "save_recent_files": True,        # 是否保存 / 显示历史文件记录
            "image_show_folder": True,        # 打开图片时是否列出同文件夹所有图片
            # 键盘 PageUp/PageDown 是否翻页（菜单「查看 → 通过按键切换页（项）」）。
            # False 时交回默认行为（例如侧栏/内容区滚动），且两处快捷键全部失效。
            "keyboard_page_nav": True,
            # 是否启用 GPU 加速（文档视图 / 图片视图走 OpenGL 视口 + 重绘合成）。
            # ⚠️ 云母 / 模糊透明效果**不再跟随本键**：它有独立开关
            # ``blur_transparent``（见下），两者互不依赖。
            "gpu_acceleration": False,
            # ── 图形效果（独立于 GPU 加速）──
            # 「启用模糊透明效果」：是否给窗口挂 DWM 材质（云母 / Acrylic）。
            # 与「启用 GPU 加速」相互独立：GPU 只决定 OpenGL 视口是否启用。
            "blur_transparent": True,
            # 「在全屏模式下禁用模糊透明效果」：**窗口最大化**时关掉材质
            # （最大化时客户区被系统拉满，材质反而显得脏）。默认开启。
            "disable_blur_in_fullscreen": True,
            # 「查看 → 播放实况照片」：动图（GIF/APNG/WebP, 多帧）是否自动播放，
            # 以及 iPhone 实况照片（HEIC + 同名 MOV）是否允许播放视频。
            "play_live_photos": True,
            # ── 设置对话框「系统」页 ──
            # 空字典 = 尚未在应用内做过选择：设置页会按安装向导的真实关联状态
            # 初始化（未走安装向导时回落到 PDF / Markdown 默认勾选）。
            "file_associations": {},
            # 历史键：自定义 URL 协议已于 2026-12 移除，恒为 False。
            # 保留键名只为不破坏旧配置文件（读到时会被忽略）。
            "lakeview_protocol": False,
        }

    def _load_config(self) -> Dict[str, Any]:
        """加载配置文件"""
        default_config = self.default_settings()

        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    config = json.load(f)
                    # 合并默认配置
                    for key, value in default_config.items():
                        if key not in config:
                            config[key] = value
                    return config
            except Exception:
                return default_config

        return default_config

    def _save_config(self):
        """保存配置文件"""
        os.makedirs(self.config_dir, exist_ok=True)
        with open(self.config_file, 'w', encoding='utf-8') as f:
            json.dump(self._config, f, indent=2, ensure_ascii=False)

    def get(self, key: str, default: Any = None) -> Any:
        """获取配置值"""
        return self._config.get(key, default)

    def set(self, key: str, value: Any):
        """设置配置值"""
        self._config[key] = value
        self._save_config()

    # ── 放映设置 ──
    #
    # 校验策略：写入时夹紧到合法区间，读取时再夹一次
    # （防止用户手改 config.json 塞入越界值）。
    # 这里同时有上下限，过长的间隔会让定时器看起来"卡住"。

    @staticmethod
    def clamp_slideshow_interval(seconds: Any) -> int:
        """把任意输入夹到合法的自动翻页间隔（秒）

        非法输入（None / 字符串 / 浮点 NaN 等）统一回落到默认值，
        保证调用方拿到的永远是 [MIN, MAX] 区间内的 int。

        Args:
            seconds: 期望的间隔秒数

        Returns:
            int: 夹紧后的秒数
        """
        try:
            value = int(seconds)
        except (TypeError, ValueError):
            return AppConfig.DEFAULT_SLIDESHOW_INTERVAL
        if value < AppConfig.MIN_SLIDESHOW_INTERVAL:
            return AppConfig.MIN_SLIDESHOW_INTERVAL
        if value > AppConfig.MAX_SLIDESHOW_INTERVAL:
            return AppConfig.MAX_SLIDESHOW_INTERVAL
        return value

    def get_slideshow_interval(self) -> int:
        """获取放映自动翻页间隔（秒，已夹紧到合法区间）"""
        raw = self._config.get("slideshow_interval", self.DEFAULT_SLIDESHOW_INTERVAL)
        return self.clamp_slideshow_interval(raw)

    def set_slideshow_interval(self, seconds: Any):
        """设置放映自动翻页间隔（秒，越界自动夹紧）"""
        self._config["slideshow_interval"] = self.clamp_slideshow_interval(seconds)
        self._save_config()

    def is_slideshow_auto_advance(self) -> bool:
        """放映时是否自动翻页（默认关闭）"""
        return bool(self._config.get("slideshow_auto_advance", False))

    def set_slideshow_auto_advance(self, enabled: bool):
        """设置放映时是否自动翻页"""
        self._config["slideshow_auto_advance"] = bool(enabled)
        self._save_config()

    def is_slideshow_loop(self) -> bool:
        """放映到末页后是否循环回首页"""
        return bool(self._config.get("slideshow_loop", False))

    def set_slideshow_loop(self, enabled: bool):
        """设置放映到末页后是否循环回首页"""
        self._config["slideshow_loop"] = bool(enabled)
        self._save_config()

    # ── 打印设置（跨会话记住上次选择）──
    DEFAULT_PRINT_SETTINGS = {
        "printer": "",          # 上次选择的打印机名（空字符串 = 系统默认）
        "range_mode": "all",    # all / current / custom
        "range_text": "",       # 自定义页码范围文本
        "copies": 1,            # 份数 [1, 999]
        "orientation": "portrait",  # portrait / landscape
        "color": "color",       # color / gray
    }

    def get_print_settings(self) -> Dict[str, Any]:
        """读取打印设置，缺失/非法项回落到默认值（夹紧）。"""
        raw = self._config.get("print_settings", {})
        if not isinstance(raw, dict):
            raw = {}
        merged = dict(self.DEFAULT_PRINT_SETTINGS)
        merged.update(raw)
        # 夹紧份数
        try:
            merged["copies"] = max(1, min(999, int(merged["copies"])))
        except (TypeError, ValueError):
            merged["copies"] = 1
        # 枚举合法性
        if merged["orientation"] not in ("portrait", "landscape"):
            merged["orientation"] = "portrait"
        if merged["color"] not in ("color", "gray"):
            merged["color"] = "color"
        if merged["range_mode"] not in ("all", "current", "custom"):
            merged["range_mode"] = "all"
        return merged

    def set_print_setting(self, key: str, value: Any):
        """写入单个打印设置项并落盘。"""
        raw = self._config.get("print_settings", {})
        if not isinstance(raw, dict):
            raw = {}
        raw[key] = value
        self._config["print_settings"] = raw
        self._save_config()

    # ── 通用设置（设置对话框「通用」页）──

    def is_auto_fit_on_resize(self) -> bool:
        """窗口变化时是否自动调整页面大小（菜单「窗口变化时自动调整页面」）。"""
        return bool(self._config.get("auto_fit_on_resize", True))

    def set_auto_fit_on_resize(self, enabled: bool):
        self._config["auto_fit_on_resize"] = bool(enabled)
        self._save_config()

    def is_save_recent_files(self) -> bool:
        """是否保存历史文件记录（关闭时开始页列表为空且不再新增记录）。"""
        return bool(self._config.get("save_recent_files", True))

    def set_save_recent_files(self, enabled: bool):
        self._config["save_recent_files"] = bool(enabled)
        self._save_config()

    def is_image_show_folder(self) -> bool:
        """打开图片时是否把同文件夹下所有图片作为页面列出。"""
        return bool(self._config.get("image_show_folder", True))

    def set_image_show_folder(self, enabled: bool):
        self._config["image_show_folder"] = bool(enabled)
        self._save_config()

    def is_keyboard_page_nav(self) -> bool:
        """键盘 PageUp/PageDown 是否翻页（菜单「通过按键切换页（项）」，默认开启）。"""
        return bool(self._config.get("keyboard_page_nav", True))

    def set_keyboard_page_nav(self, enabled: bool):
        """开关键盘 PageUp/PageDown 翻页（写盘失败由调用方兜底，不影响运行）。"""
        self._config["keyboard_page_nav"] = bool(enabled)
        self._save_config()

    # ── 图形设置（设置对话框「系统」页：GPU 加速 + 云母）──

    def is_gpu_acceleration(self) -> bool:
        """是否启用 GPU 加速（默认关闭；云母效果跟随本开关）。"""
        return bool(self._config.get("gpu_acceleration", False))

    def set_gpu_acceleration(self, enabled: bool):
        """启用/关闭 GPU 加速（写盘失败由调用方兜底，不影响运行）。"""
        self._config["gpu_acceleration"] = bool(enabled)
        self._save_config()

    # ── 模糊透明（云母 / Acrylic）效果开关 ──
    #
    # 与「GPU 加速」**相互独立**：
    #   * GPU 加速只决定文档 / 图片视口是否走 OpenGL；
    #   * 模糊透明只决定窗口是否挂 DWM 背景材质。
    # 两者可以任意组合（例如 GPU 关、材质开）。

    def is_blur_transparent(self) -> bool:
        """是否启用模糊透明（云母 / Acrylic）效果（默认开启）。

        该开关独立于 :meth:`is_gpu_acceleration`：GPU 加速关闭时，
        材质效果仍可单独开启。
        """
        return bool(self._config.get("blur_transparent", True))

    def set_blur_transparent(self, enabled: bool):
        """启用/关闭模糊透明效果（写盘失败由调用方兜底，不影响运行）。"""
        self._config["blur_transparent"] = bool(enabled)
        self._save_config()

    def is_disable_blur_in_fullscreen(self) -> bool:
        """F11 全屏时是否禁用模糊透明效果（默认开启）。

        语义（用户 2026-12-12 澄清）：这里的「全屏」= **F11 全屏 /
        菜单「查看 → 全屏」**（``showFullScreen()``），**不是**窗口最大化。
        放映模式恒定不显示任何透明模糊效果，不受本键影响。
        """
        return bool(self._config.get("disable_blur_in_fullscreen", True))

    def set_disable_blur_in_fullscreen(self, enabled: bool):
        """设置「全屏时禁用模糊透明效果」（写盘失败由调用方兜底）。"""
        self._config["disable_blur_in_fullscreen"] = bool(enabled)
        self._save_config()

    # ── 视觉效果（设置页「视觉效果」分组）───────────────────────────
    #
    # 三个开关彼此独立，但**全局模糊透明是总开关**：
    #   · 全局模糊透明      —— 整个窗口挂 DWM 背景材质（Acrylic）
    #   · 放映背景模糊透明  —— 放映（--slideshow 子进程）时窗口背景也用材质
    #   · 查看视图背景模糊透明 —— 文档视图区的**空白处**透出窗口材质
    # 后两者仅在全局开启时才有意义。

    def is_slideshow_blur_transparent(self) -> bool:
        """放映时是否启用模糊透明背景（默认关闭，保持放映背景纯色无效果）。"""
        return bool(self._config.get("slideshow_blur_transparent", False))

    def set_slideshow_blur_transparent(self, enabled: bool):
        """启用/关闭放映背景模糊透明（写盘失败由调用方兜底）。"""
        self._config["slideshow_blur_transparent"] = bool(enabled)
        self._save_config()

    def is_view_blur_transparent(self) -> bool:
        """文档视图区背景是否透出模糊透明效果（**默认关闭**）。

        指页面**以外**的空白区域透出窗口材质；PDF 页面本身自带白底，
        不受影响。

        ⚠️ 2026-12-12 改为**默认关闭**：视图区透明是把滚动区视口调色板设成
        全透明，**必须有窗口 alpha 表面兜底**才好看；一旦 alpha 表面没建
        （材质未挂 / 平台不支持 / 已禁用），透明视口就直接显示为**纯黑**，
        用户会以为「图片没有渲染」（真机实测踩过）。要开启请确认材质确实生效。
        """
        return bool(self._config.get("view_blur_transparent", False))

    # ── 更新（通道 / 代理 / 认证）──────────────────────────────────
    # 后端能力在 utils/auto_update.py 与 utils/updater.py 里早已完整
    # （双通道检查、逐文件 sha256 差异计划、独立更新器进程），
    # 这里只补配置读写与代理 URL 拼装，供设置页「更新」页签使用。

    # ── 更新代理类型（http / socks5 / socks4）──────────────────────
    def get_update_proxy_type(self) -> str:
        """代理协议：``http``（默认）/ ``socks5`` / ``socks4``。"""
        value = str(self._config.get("update_proxy_type", "http") or "http").lower()
        return value if value in ("http", "socks5", "socks4") else "http"

    def set_update_proxy_type(self, kind: str) -> None:
        value = str(kind or "http").lower()
        self._config["update_proxy_type"] = (
            value if value in ("http", "socks5", "socks4") else "http")
        self._save_config()

    # ── 语言包自动装载（安装包不再带语言包，首启动按系统语言下载）──
    def is_langpack_autoload_done(self) -> bool:
        return bool(self._config.get("langpack_autoload_done", False))

    def set_langpack_autoload_done(self, done: bool = True) -> None:
        self._config["langpack_autoload_done"] = bool(done)
        self._save_config()

    # ── GitHub 加速节点（检查更新与下载共用）──────────────────────
    def get_github_mirrors(self):
        """镜像列表：``None`` = 用内置默认；``[]`` = 只用直连。"""
        value = self._config.get("github_mirrors")
        if value is None:
            return None
        if isinstance(value, list):
            return [str(v) for v in value]
        return None

    def set_github_mirrors(self, mirrors) -> None:
        self._config["github_mirrors"] = [str(m) for m in (mirrors or [])]
        self._save_config()

    # ── 自动检查更新（启动后后台静默检查）──────────────────────────
    def is_auto_check_update(self) -> bool:
        """是否在启动后自动检查更新（默认 True）。"""
        return bool(self._config.get("auto_check_update", True))

    def set_auto_check_update(self, enabled: bool) -> None:
        self._config["auto_check_update"] = bool(enabled)
        self._save_config()

    def get_update_check_interval_hours(self) -> int:
        """自动检查间隔（小时，默认 24；下限 1，避免每启动一次都联网）。"""
        try:
            value = int(self._config.get("update_check_interval_hours", 24))
        except (TypeError, ValueError):
            value = 24
        return max(1, value)

    # ── 后台更新服务（Lvus）──────────────────────────────────────────
    # 服务本体在 utils/update_service.py，安装/卸载只由 LakeViewInstaller.iss
    # 负责；这里只存「多久查一次」这一个参数。
    def get_update_service_interval_hours(self) -> int:
        """``Lvus`` 后台服务的检查间隔（小时）。

        默认 **6**；下限 1（避免空转刷 API 被限流），上限 168（一周，
        再长就等于关掉了）。
        """
        try:
            value = int(self._config.get("update_service_interval_hours", 6))
        except (TypeError, ValueError):
            value = 6
        return max(1, min(168, value))

    def set_update_service_interval_hours(self, hours) -> None:
        """写入后台服务检查间隔（夹到 1–168，留给设置页接线用）。"""
        try:
            value = int(hours)
        except (TypeError, ValueError):
            value = 6
        self._config["update_service_interval_hours"] = max(1, min(168, value))
        self._save_config()

    # ── 灰度推送（规格 §7.2）与「立即获取」（§7.3）──────────────────

    def get_machine_uid(self) -> str:
        """本机随机 UUID（**首次访问时生成并持久化**，不是硬件指纹）。

        用途：灰度推送的稳定分桶（``sha256(machine_uid + version) % 100``）。
        必须是随机值且**稳定不变**——硬件指纹会泄露设备信息，且换网卡/插拔
        硬件会让同一台机器反复进出灰度分组，结果不可复现。
        """
        value = str(self._config.get("machine_uid", "") or "").strip()
        if len(value) == 32 and all(c in "0123456789abcdef" for c in value.lower()):
            return value.lower()
        try:
            import uuid
            value = uuid.uuid4().hex
        except Exception:  # noqa: BLE001 - 极端环境下退化为时间戳
            import time
            value = ("%032x" % int(time.time() * 1000))[:32]
        self._config["machine_uid"] = value
        try:
            self._save_config()
        except Exception:  # noqa: BLE001 - 写盘失败也不能让分桶崩
            pass
        return value

    def get_update_on_metered(self) -> bool:
        """是否允许在**按流量计费**的网络上下载更新（默认 False）。"""
        return bool(self._config.get("update_on_metered", False))

    def set_update_on_metered(self, enabled: bool) -> None:
        self._config["update_on_metered"] = bool(enabled)
        self._save_config()

    def get_early_access(self) -> bool:
        """「当更新发布时立即获取」：True = 跳过灰度限制（默认 False）。"""
        return bool(self._config.get("early_access", False))

    def set_early_access(self, enabled: bool) -> None:
        self._config["early_access"] = bool(enabled)
        self._save_config()

    def get_last_update_check(self) -> float:
        """上次自动检查的时间戳（秒）；0 表示从未检查。"""
        try:
            return float(self._config.get("last_update_check", 0) or 0)
        except (TypeError, ValueError):
            return 0.0

    def set_last_update_check(self, timestamp: float) -> None:
        self._config["last_update_check"] = float(timestamp)
        self._save_config()

    def is_update_channel(self) -> str:
        """更新通道：``"release"``（正式版，默认）或 ``"beta"``（测试版）。"""
        value = str(self._config.get("update_channel", "release") or "release")
        return "beta" if value.strip().lower() == "beta" else "release"

    def set_update_channel(self, channel: str):
        """写入更新通道（非 beta 一律落 release，避免脏值扩散）。"""
        norm = "beta" if str(channel or "").strip().lower() == "beta" else "release"
        self._config["update_channel"] = norm
        self._save_config()

    def get_update_proxy(self) -> str:
        """代理服务器地址；空串表示**跟随系统代理**。"""
        return str(self._config.get("update_proxy", "") or "")

    def set_update_proxy(self, proxy: str):
        self._config["update_proxy"] = str(proxy or "").strip()
        self._save_config()

    def get_update_proxy_user(self) -> str:
        """代理认证用户名；留空表示不需要认证，或地址里已自带 user:pass@。"""
        return str(self._config.get("update_proxy_user", "") or "")

    def set_update_proxy_user(self, user: str):
        self._config["update_proxy_user"] = str(user or "")
        self._save_config()

    def get_update_proxy_password(self) -> str:
        """代理认证密码（明文存于用户配置，仅本机可读）。"""
        return str(self._config.get("update_proxy_password", "") or "")

    def set_update_proxy_password(self, password: str):
        self._config["update_proxy_password"] = str(password or "")
        self._save_config()

    def build_update_proxy_url(self) -> str:
        """把「地址 + 用户名 + 密码」拼成 auto_update 需要的代理 URL。

        规则（顺序重要，避免把认证叠加两次）：
          * 地址为空 → ``""``（调用方按「跟随系统代理」处理）；
          * 地址里**已有 ``@``**（用户自己写了 ``user:pass@``）→ 原样返回，
            **不再**拼接用户名密码；
          * 地址无 scheme（``127.0.0.1:7890``）→ 补 ``http://``；
          * 用户名/密码非空 → 插入到 ``scheme://`` 之后，
            用户名与密码都做 percent-encode（``@`` ``:`` ``/`` 等会影响
            解析，必须转义）；
          * 用户名密码都为空 → 只补 scheme，不带认证段。
        """
        raw = self.get_update_proxy().strip()
        if not raw:
            return ""
        if "://" in raw:
            scheme, rest = raw.split("://", 1)
        else:
            scheme, rest = "http", raw
        # 地址里已带认证（user:pass@host）→ 尊重用户写法，不再叠加
        if "@" in rest:
            return "%s://%s" % (scheme, rest)
        user = self.get_update_proxy_user()
        password = self.get_update_proxy_password()
        if not user and not password:
            return "%s://%s" % (scheme, rest)
        from urllib.parse import quote
        auth = quote(user, safe="")
        if password:
            auth += ":" + quote(password, safe="")
        return "%s://%s@%s" % (scheme, auth, rest)

    def set_view_blur_transparent(self, enabled: bool):
        """启用/关闭查看视图背景模糊透明（写盘失败由调用方兜底）。"""
        self._config["view_blur_transparent"] = bool(enabled)
        self._save_config()

    # ── 已「卸载」的语言包（安装目录内的包不能删文件，改为禁用）──────
    # 语言包随安装包分发在 _internal/langs，删它需要管理员权限；用户点
    # 「卸载」时把 code 记到这里，scan_packs() 过滤掉即可，效果与删除等价。

    def get_disabled_lang_packs(self) -> list:
        value = self._config.get("disabled_lang_packs", [])
        return [str(v) for v in value] if isinstance(value, list) else []

    def set_disabled_lang_packs(self, codes) -> None:
        self._config["disabled_lang_packs"] = sorted({str(c) for c in (codes or [])})
        self._save_config()

    def add_disabled_lang_pack(self, code: str) -> None:
        codes = set(self.get_disabled_lang_packs()); codes.add(str(code))
        self.set_disabled_lang_packs(codes)

    def remove_disabled_lang_pack(self, code: str) -> None:
        codes = [c for c in self.get_disabled_lang_packs()
                 if c.lower() != str(code).lower()]
        self.set_disabled_lang_packs(codes)

    # ── 界面语言（BCP-47：zh-CN / zh-TW / en-US / ja-JP …）──────
    # 翻译采用「词典 + 控件树遍历」（见 utils/i18n.py），切换后需重启生效。
    # 语言包可无限扩展（规格 v2 §0），因此这里**不再白名单**：任意合法
    # BCP-47 代码都接受，只是读到时统一归一化（旧配置里的 zh_CN 自动变 zh-CN）。

    def get_ui_language(self) -> str:
        """界面语言代码（BCP-47 归一化后）；默认 ``zh-CN``。"""
        raw = str(self._config.get("ui_language", "zh-CN") or "zh-CN")
        try:
            from utils.lang_pack import normalize_code
            return normalize_code(raw) or "zh-CN"
        except Exception:  # noqa: BLE001 - 极早期导入失败按旧值兜底
            return "zh-CN"

    def set_ui_language(self, code: str) -> None:
        try:
            from utils.lang_pack import normalize_code
            value = normalize_code(code) or "zh-CN"
        except Exception:  # noqa: BLE001
            value = str(code or "zh-CN")
        self._config["ui_language"] = value
        self._save_config()

    # ── 媒体播放（菜单「查看 → 播放实况照片」）──

    def is_play_live_photos(self) -> bool:
        """是否允许播放动图与实况照片视频（默认开启）。

        Returns:
            bool: True 表示打开动图时自动播放、实况照片允许播放视频。
        """
        return bool(self._config.get("play_live_photos", True))

    def set_play_live_photos(self, enabled: bool):
        """开/关动图与实况照片播放（写盘失败由调用方兜底，不影响运行）。"""
        self._config["play_live_photos"] = bool(enabled)
        self._save_config()

    # ── 系统设置（设置对话框「系统」页）──

    def get_file_associations(self) -> Dict[str, bool]:
        """返回 ``{扩展名: 是否关联}``；非法数据回落到空字典。"""
        raw = self._config.get("file_associations", {})
        if not isinstance(raw, dict):
            return {}
        return {k: bool(v) for k, v in raw.items()
                if isinstance(k, str) and k.startswith(".")}

    def set_file_associations(self, associations: Dict[str, bool]):
        self._config["file_associations"] = {
            str(k): bool(v) for k, v in dict(associations).items()}
        self._save_config()

    def reset_to_defaults(self):
        """重置为默认配置"""
        self._config = self.default_settings()
        self._save_config()

    # ── 最近文件（开始页「最近」列表数据源）──
    MAX_RECENT_FILES = 20

    def get_recent_files(self) -> list:
        """返回最近打开的文件列表（绝对路径，最新在前）。

        关闭「保存历史文件记录」后直接返回空列表，开始页随之显示「暂无最近文件」；
        调用方（开始页）应自行剔除已不存在的文件。
        """
        if not self.is_save_recent_files():
            return []
        raw = self._config.get("recent_files", [])
        if not isinstance(raw, list):
            return []
        result = []
        for item in raw:
            if isinstance(item, str) and item and item not in result:
                result.append(item)
        return result

    def add_recent_file(self, path: str):
        """记录一个最近打开的文件：绝对化、去重、置顶、限长、落盘。"""
        if not path or not self.is_save_recent_files():
            return
        try:
            abspath = os.path.abspath(path)
        except Exception:
            abspath = path
        recents = self.get_recent_files()
        recents = [p for p in recents if p != abspath]
        recents.insert(0, abspath)
        if len(recents) > self.MAX_RECENT_FILES:
            recents = recents[:self.MAX_RECENT_FILES]
        self._config["recent_files"] = recents
        self._save_config()

    def clear_recent_files(self):
        """清空最近文件列表并落盘。"""
        self._config["recent_files"] = []
        self._save_config()
