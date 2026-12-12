# -*- coding: utf-8 -*-
"""**整模块替换** ``winreg`` 的测试基础设施（生产机红线）。

为什么必须整模块替换
--------------------
2026-12 发生过一次**真实注册表删除**：某套件把「毒丸」逐个 ``setattr`` 到
``winreg`` 模块属性上，而生产代码写的却是**函数内** ``import winreg``。只要
有一条调用路径没被 monkeypatch 覆盖（当时是新增的「递归删除旧通用 ProgID
子树」），毒丸就形同虚设，测试真的删掉了
``HKCU\\Software\\Classes\\LakeView.Document``。

因此本模块给出唯一正确做法：

1. 造一个 ``__file__ == :data:`FAKE_FILE_MARKER``` 的内存 winreg 模块；
2. **整体替换** ``sys.modules["winreg"]``——且必须发生在导入
   ``utils.file_association`` **之前**（否则已绑定的名字仍指向真件）；
3. 入口调用 :func:`assert_fake_winreg`，只要拿到的不是假件就直接
   ``SystemExit``（宁可整套失败，也绝不在真注册表上跑）；
4. 额外提供 :func:`poison_real_winreg` 作为第二道防线：真实写 API 一旦被
   调用立即抛异常并记录（能抓到「绕过 sys.modules」的写法，例如
   ``from winreg import SetValueEx``）。

用法（每个套件文件顶部）::

    from tests._fake_winreg import install_fake_winreg, assert_fake_winreg
    WINREG = install_fake_winreg()      # 必须在 import utils.file_association 之前
    assert_fake_winreg()

    from utils import file_association as fa   # 之后才导入被测模块

只读真机快照（用于「本机未被改动」的凭证）::

    from tests._fake_winreg import print_readonly_snapshot
    print_readonly_snapshot()
"""

from __future__ import annotations

import sys
import types

FAKE_FILE_MARKER = "<fake-winreg>"

# 真实 winreg 的引用（**在本模块被导入时**抓取，之后 sys.modules 被替换也不受影响）
try:  # pragma: no cover - 仅 Windows 有 winreg
    import winreg as _REAL_WINREG  # type: ignore
except ImportError:  # pragma: no cover
    _REAL_WINREG = None

# 假件里的根键「名字」（不是数值句柄，避免和真实整数句柄混淆）
HKCU = "HKEY_CURRENT_USER"
HKLM = "HKEY_LOCAL_MACHINE"
HKCR = "HKEY_CLASSES_ROOT"
HKU = "HKEY_USERS"
HKCC = "HKEY_CURRENT_CONFIG"

KEY_READ = 0x20019
KEY_WRITE = 0x20006
KEY_SET_VALUE = 0x0002
KEY_ALL_ACCESS = 0xF003F

REG_NONE = 0
REG_SZ = 1
REG_EXPAND_SZ = 2
REG_BINARY = 3
REG_DWORD = 4
REG_MULTI_SZ = 7

_ROOTS = (HKCU, HKLM, HKCR, HKU, HKCC)
_REAL_WRITE_APIS = ("CreateKey", "CreateKeyEx", "SetValue", "SetValueEx",
                    "DeleteKey", "DeleteKeyEx", "DeleteValue", "SaveKey",
                    "RestoreKey", "LoadKey")


def _norm(subkey) -> str:
    """归一化子键路径（``/`` → ``\\``，小写，去首尾反斜杠）。"""
    return str(subkey or "").replace("/", "\\").strip("\\").lower()


class RegistryStore:
    """内存注册表：``{(root, subkey) -> {name_lower: (value, type)}}`` + 操作明细。

    与真实注册表一致的两条语义（踩过坑，务必保留）：

    * ``ensure()`` 会**隐式建出所有祖先键**——真实注册表建子键时父键自动存在，
      少了这一点，「递归删除 ProgID 子树」的用例会假通过；
    * ``DeleteKey`` 只删「键」本身（含其值），**不**递归删子键；子键存在时真实
      API 会返回 ``OSError(5)`` 拒绝删除，这里同样拒绝。
    """

    def __init__(self) -> None:
        self.data = {}
        self.writes = []          # [(subkey, name, value)]
        self.value_deletes = []   # [(subkey, name)]
        self.key_deletes = []     # [subkey]
        self.reads = []           # [(subkey, name)]

    # ── 基本操作 ──
    def ensure(self, root, subkey):
        """建键并隐式建出祖先（返回该键的 value 字典）。"""
        name = _norm(subkey)
        parts = name.split("\\") if name else []
        for index in range(1, len(parts) + 1):
            self.data.setdefault((root, "\\".join(parts[:index])), {})
        return self.data[(root, name)]

    def exists(self, root, subkey) -> bool:
        return (root, _norm(subkey)) in self.data

    def put(self, root, subkey, name="", value="", typ=REG_SZ):
        self.ensure(root, subkey)[str(name).lower()] = (value, typ)
        self.writes.append((_norm(subkey), str(name), value))

    def get(self, root, subkey, name="", default=None):
        values = self.data.get((root, _norm(subkey)))
        if values is None:
            return default
        item = values.get(str(name).lower())
        return default if item is None else item[0]

    def delete_value(self, root, subkey, name):
        values = self.data.get((root, _norm(subkey)))
        key = str(name).lower()
        if values is None or key not in values:
            raise FileNotFoundError(2, "系统找不到指定的文件。")
        del values[key]
        self.value_deletes.append((_norm(subkey), str(name)))

    def delete_key(self, root, subkey):
        name = _norm(subkey)
        if (root, name) not in self.data:
            raise FileNotFoundError(2, "系统找不到指定的文件。")
        prefix = name + "\\"
        if any(k[0] == root and k[1].startswith(prefix) for k in self.data):
            raise OSError(5, "拒绝访问。")   # 与真实 API 一致：子键存在时不可删
        del self.data[(root, name)]
        self.key_deletes.append(name)

    def children(self, root, subkey):
        prefix = _norm(subkey)
        prefix = (prefix + "\\") if prefix else ""
        found = []
        for (kroot, kname) in self.data:
            if kroot == root and kname.startswith(prefix) and kname != prefix:
                rest = kname[len(prefix):]
                if "\\" not in rest and rest:
                    found.append(rest)
        return sorted(found)

    def snapshot(self):
        """返回 ``{(root, subkey): {name: value}}`` 的浅拷贝（便于前后对比）。"""
        return {(root, sub): {n: v[0] for n, v in vals.items()}
                for (root, sub), vals in self.data.items()}


class _Key:
    """假键句柄（支持 ``with``）。"""

    def __init__(self, store, root, subkey):
        self.store = store
        self.root = root
        self.subkey = _norm(subkey)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __repr__(self):
        return "<fake-key %s\\%s>" % (self.root, self.subkey)


def _root_of(key) -> str:
    """从键句柄 / 根键常量取出根名。"""
    if isinstance(key, _Key):
        return key.root
    if key in _ROOTS:
        return key
    raise TypeError("假 winreg 只接受根键常量或假键句柄：%r" % (key,))


def _sub_of(key) -> str:
    return key.subkey if isinstance(key, _Key) else ""


def build_module(store: RegistryStore) -> types.ModuleType:
    """按给定 store 造一个 winreg 替身模块（``__file__`` 带标记）。"""
    mod = types.ModuleType("winreg")
    mod.__file__ = FAKE_FILE_MARKER
    mod.__doc__ = "内存假 winreg（tests/_fake_winreg.py），绝不触碰真实注册表"

    def _join(key, subkey):
        base = _sub_of(key)
        sub = _norm(subkey)
        return (base + "\\" + sub) if base and sub else (sub or base)

    # ── 只读 ──
    def OpenKey(key, subkey, reserved=0, access=KEY_READ):
        root, full = _root_of(key), _join(key, subkey)
        if (root, full) not in store.data:
            raise FileNotFoundError(2, "系统找不到指定的文件。")
        store.reads.append((full, "<open>"))
        return _Key(store, root, full)

    def QueryValueEx(key, name):
        root, full = _root_of(key), _sub_of(key)
        values = store.data.get((root, full))
        item = None if values is None else values.get(str(name).lower())
        if item is None:
            raise FileNotFoundError(2, "系统找不到指定的文件。")
        store.reads.append((full, str(name)))
        return (item[0], item[1])

    def EnumKey(key, index):
        root, full = _root_of(key), _sub_of(key)
        names = store.children(root, full)
        if index < 0 or index >= len(names):
            raise OSError(259, "没有更多数据。")
        return names[index]

    def QueryInfoKey(key):
        root, full = _root_of(key), _sub_of(key)
        values = store.data.get((root, full), {})
        return (len(store.children(root, full)), len(values), 0)

    # ── 写（全部只落在内存里）──
    def CreateKeyEx(key, subkey, reserved=0, access=KEY_WRITE,
                    class_=None, options=0):
        # 真实 API 只返回键句柄（`with winreg.CreateKeyEx(...) as key`），不返回元组
        root, full = _root_of(key), _join(key, subkey)
        existed = (root, full) in store.data
        store.ensure(root, full)
        handle = _Key(store, root, full)
        handle.disposition = 0 if existed else 1
        return handle

    def CreateKey(key, subkey, reserved=0, class_=None, options=0):
        return CreateKeyEx(key, subkey, reserved, KEY_WRITE, class_, options)

    def SetValueEx(key, name, reserved, reg_type, data):
        root, full = _root_of(key), _sub_of(key)
        store.ensure(root, full)[str(name).lower()] = (data, reg_type)
        store.writes.append((full, str(name), data))

    def DeleteValue(key, name):
        store.delete_value(_root_of(key), _sub_of(key), name)

    def DeleteKey(key, subkey=None):
        root = _root_of(key)
        full = _sub_of(key) if subkey is None else _join(key, subkey)
        store.delete_key(root, full)

    def DeleteKeyEx(key, subkey=None, access=KEY_WRITE, reserved=0):
        DeleteKey(key, subkey)

    def CloseKey(_key):
        return None

    def FlushKey(_key):
        return None

    for name, value in (
            ("HKEY_CURRENT_USER", HKCU), ("HKEY_LOCAL_MACHINE", HKLM),
            ("HKEY_CLASSES_ROOT", HKCR), ("HKEY_USERS", HKU),
            ("HKEY_CURRENT_CONFIG", HKCC),
            ("KEY_READ", KEY_READ), ("KEY_WRITE", KEY_WRITE),
            ("KEY_SET_VALUE", KEY_SET_VALUE),
            ("KEY_ALL_ACCESS", KEY_ALL_ACCESS),
            ("REG_NONE", REG_NONE), ("REG_SZ", REG_SZ),
            ("REG_EXPAND_SZ", REG_EXPAND_SZ), ("REG_BINARY", REG_BINARY),
            ("REG_DWORD", REG_DWORD), ("REG_MULTI_SZ", REG_MULTI_SZ),
            ("OpenKey", OpenKey), ("QueryValueEx", QueryValueEx),
            ("QueryInfoKey", QueryInfoKey), ("EnumKey", EnumKey),
            ("CreateKey", CreateKey), ("CreateKeyEx", CreateKeyEx),
            ("SetValue", SetValueEx), ("SetValueEx", SetValueEx),
            ("DeleteValue", DeleteValue), ("DeleteKey", DeleteKey),
            ("DeleteKeyEx", DeleteKeyEx), ("CloseKey", CloseKey),
            ("FlushKey", FlushKey)):
        setattr(mod, name, value)
    return mod


class FakeWinreg:
    """``install_fake_winreg()`` 的返回值：持有假模块与假 store。"""

    def __init__(self, store: RegistryStore = None):
        self.store = store if store is not None else RegistryStore()
        self.module = build_module(self.store)
        self._saved = None
        self.installed = False

    # ── 安装 / 还原 ──
    def install(self):
        self._saved = sys.modules.get("winreg")
        sys.modules["winreg"] = self.module
        self.installed = True
        return self

    def restore(self):
        if not self.installed:
            return
        if self._saved is not None:
            sys.modules["winreg"] = self._saved
        else:
            sys.modules.pop("winreg", None)
        self.installed = False

    def __enter__(self):
        return self.install() if not self.installed else self

    def __exit__(self, *_exc):
        self.restore()
        return False

    # ── 便捷断言 ──
    def assert_untouched(self, label=""):
        """断言假注册表零写入 / 零删除（用于「不该动」的用例）。"""
        bad = (self.store.writes, self.store.value_deletes,
               self.store.key_deletes)
        if any(bad):
            raise AssertionError("%s 假注册表发生了变更: writes=%r deletes=%r "
                                 "key_deletes=%r" % (label, self.store.writes,
                                                     self.store.value_deletes,
                                                     self.store.key_deletes))


def install_fake_winreg(store: RegistryStore = None) -> FakeWinreg:
    """立即把假 winreg 装进 ``sys.modules``（**在导入被测模块之前**调用）。"""
    return FakeWinreg(store).install()


def current_module():
    """当前 ``sys.modules['winreg']``。"""
    return sys.modules.get("winreg")


def is_fake_winreg(module=None) -> bool:
    """判断给定模块（默认取 ``sys.modules['winreg']``）是不是假件。"""
    mod = current_module() if module is None else module
    return getattr(mod, "__file__", "") == FAKE_FILE_MARKER


def assert_fake_winreg(module=None):
    """入口守卫：不在假件上跑测试就直接退出（生产机红线）。"""
    mod = current_module() if module is None else module
    marker = getattr(mod, "__file__", "")
    if marker != FAKE_FILE_MARKER:
        raise SystemExit(
            "拒绝在真实 winreg 上跑测试：sys.modules['winreg'].__file__ = %r"
            "（期望 %r）。请在导入 utils.file_association 之前调用 "
            "install_fake_winreg()。" % (marker, FAKE_FILE_MARKER))
    return mod


class RealWritePoison:
    """毒丸：把**真实** ``winreg`` 的写 API 换成「一调用就抛」的探针。"""

    def __init__(self, real=None):
        self.real = _REAL_WINREG if real is None else real
        self.calls = []
        self._saved = {}

    def __enter__(self):
        if self.real is None:
            return self
        for name in _REAL_WRITE_APIS:
            if hasattr(self.real, name):
                self._saved[name] = getattr(self.real, name)
                setattr(self.real, name, self._make(name))
        return self

    def __exit__(self, *_exc):
        for name, original in self._saved.items():
            setattr(self.real, name, original)
        self._saved.clear()
        return False

    def _make(self, name):
        def _boom(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            raise RuntimeError(
                "毒丸：真实注册表写 API 被调用 -> winreg.%s（生产机禁止写入）"
                % name)
        return _boom


def poison_real_winreg(real=None) -> RealWritePoison:
    """返回并进入一个真实写 API 毒丸（也可用 ``with``）。"""
    poison = RealWritePoison(real)
    poison.__enter__()
    return poison


# ── 只读真机快照（凭证用）──────────────────────────────────────────────

_SNAPSHOT_KEYS = (
    ("tif_default", r"Software\Classes\.tif", ""),
    ("tiff_default", r"Software\Classes\.tiff", ""),
    ("jpg_default", r"Software\Classes\.jpg", ""),
    ("legacy_progid_key", r"Software\Classes\LakeView.Document", None),
    ("jpg_userchoice", (r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                        r"\FileExts\.jpg\UserChoice"), "ProgId"),
    ("tif_userchoice", (r"Software\Microsoft\Windows\CurrentVersion\Explorer"
                        r"\FileExts\.tif\UserChoice"), "ProgId"),
)


def readonly_snapshot(real=None) -> dict:
    """**只读**读取真机注册表关键值（绝不含任何写/删调用）。

    Args:
        real: 真实 winreg 模块；默认用本模块导入时抓到的那个。

    Returns:
        dict: 每个键的 ``"<value>"`` 或 ``"<key missing>"`` /
        ``"<value missing>"``，非 Windows 时全部为 ``"<no-winreg>"``。
    """
    mod = _REAL_WINREG if real is None else real
    out = {}
    if mod is None:
        return {name: "<no-winreg>" for name, _k, _v in _SNAPSHOT_KEYS}
    for label, subkey, value_name in _SNAPSHOT_KEYS:
        try:
            key = mod.OpenKey(mod.HKEY_CURRENT_USER, subkey, 0, mod.KEY_READ)
        except (FileNotFoundError, OSError):
            out[label] = "<key missing>"
            continue
        try:
            if value_name is None:
                out[label] = "<key exists>"
            else:
                try:
                    out[label] = mod.QueryValueEx(key, value_name)[0]
                except FileNotFoundError:
                    out[label] = "<value missing>"
        finally:
            try:
                mod.CloseKey(key)
            except OSError:
                pass
    return out


def print_readonly_snapshot(prefix="[真机只读快照]"):
    """打印真机只读快照（作为「本机未被进一步改动」的凭证）。"""
    snap = readonly_snapshot()
    for label, _subkey, _name in _SNAPSHOT_KEYS:
        print("%s %-16s = %r" % (prefix, label, snap.get(label)))
    return snap
