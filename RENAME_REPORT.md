# 彻底去 snb：包名与全量引用更名（2026-09-17 收尾）

## 范围（用户确认：彻底去 snb，包名也改名）
原项目名/包名 `snb_viewer`（关联三星 S Note / SNB）已**全量移除并更名**为 `lake_view` / Lake View。

## 改动清单

### 1. 文件重命名（mv，未 rm）
- `gui/snb_viewer.py` → `gui/lake_view.py`
- `snb_viewer.spec` → `lake_view.spec`

### 2. 代码标识符统一
| 项 | 旧值 | 新值 | 位置 |
|---|---|---|---|
| 单实例 IPC 通道 | `SNoteTools_LakeView_IPC_v1` | `LakeView_IPC_v1` | `utils/single_instance.py` |
| 单实例互斥量 | `SNoteTools_LakeView_SingleInstance_Mutex_v1` | `LakeView_SingleInstance_Mutex_v1` | `utils/single_instance.py` / `viewer.py` |
| 测试用标识符 | `SNoteTools_LakeView_*` | `LakeView_*` | `test_all.py` |
| AppUserModelID (AUMID) | `snotetools.lakeview.viewer.1` | `lakeview.viewer.1` | `viewer.py` / `gui/lake_view.py` / `utils/resources.py` |
| IPC 激活窗口匹配 | `"snb_viewer" in title` | `"lake_view" in title` | `utils/single_instance.py` |
| PID 缓存目录 | `SNoteTools` | `LakeView` | `utils/single_instance.py` |
| 模块导入 | `from gui.snb_viewer import ...` | `from gui.lake_view import ...` | `viewer.py` / `gui/slideshow.py` / `.qa_tmp/*` |

### 3. 文档 / 配置去品牌字
`README.md`、`CHANGELOG.md`、`LakeViewInstaller.iss`（删除 S NOTE/SNOTE/SNB 旧产品卸载匹配，仅保留 `LAKE VIEW`）、`install_dependencies.bat`、`requirements-win7.txt`、`gui/pdf_renderer.py`、`overview.md`、`build.py`、`LakeView.spec` 全部统一为 `lake_view`。

## 验证结果
- `py_compile`：全部改动文件通过。
- offscreen 导入冒烟：`import viewer` / `import utils.single_instance` 正常；`IPC_SERVER_NAME`、`MUTEX_NAME` 已为 `LakeView_*`。
- `test_all.py`：**39/39 OK**。
- 全量重建（`build.py` 先清所有旧产物再构建，BUILD_EXIT=0）：
  - exe：`dist/view/view.exe`
  - 安装包：`setup/release/Lake View_1.2.020260917-M.exe`（53.2 MB）
  - 新 `build/lake_view/PYZ-00.toc` 仅含 `gui.lake_view`，**零** `gui.snb_viewer` 引用。
  - `view_icon.ico` 与 `qico.dll` 图标引擎均打进包。

## 备注
- 旧的 `build/snb_viewer` 残留目录因 build.py 现按 `build/lake_view` 清理而未被自动匹配，已手动移入 `build_trash/`。
- `.workbuddy/memory/` 下历史日期日志保留旧名（历史记录），仅 `MEMORY.md` 当前约定已同步更新。
