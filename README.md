# ai-periph-monitor · 无线外设电量监视器

Windows 无线外设电量监测与配置工具，提供主界面、任务栏数字电量、桌面挂件和低电量提醒。针对已适配设备提供 DPI、回报率和部分灯光配置；另附独立的多品牌 HID 诊断工具。

主程序 **v1.1.1** 新增主界面一键脱敏诊断导出、基于 `devices.json` 的设备库热更新（SHA-256 校验、免重启热重载与复杂私有协议提醒）以及程序更新提醒（手动检查 + 每日静默红点）。此前 v1.0.6 的罗技 GPW 一代 LIGHTSPEED 电量与 ROG Omni 无线/USB 合并修复均已完整包含。[查看更新日志](CHANGELOG.md) · [查看适配范围和验证结果](docs/DEVICE_MATRIX.md#gpw1)

配套独立诊断工具仍为 **v1.5.1**，构建标识为 `20261207-s9-widget`。


**作者：雪落a · B站 ID：雪落a77 · 个人站：https://xueluo.online**

[下载最新版本](https://github.com/Xueluoa1/ai-periph-monitor/releases/latest) · [软件操作手册](docs/USER_GUIDE.md) · [品牌型号适配](docs/SUPPORT.md) · [完整型号细表](docs/DEVICE_MATRIX.md) · [作者声明与致谢](AUTHOR_STATEMENT.md)

灵感来自 B站 **硅基SZ酱** 的视频和 [2.4G-battery-viewer](https://github.com/yszyszysz233/2.4G-battery-viewer)。在原有基础上优化 UI，扩展和完善蓝牙设备电量监测、2.4G 鼠标 DPI 设置、键鼠按键/滚轮与鼠标实际回报率测试、桌面挂件、任务栏显示、低电量提醒、浅色/暗色主题，并适配更多品牌型号。原项目已含蓝牙基础模块，本项目继续完善其集成与状态处理。

**源码完整公开，免费分享；后续更新随缘。** 采用 MIT 许可证。作者不希望被拿去售卖、改名换皮收费或付费解锁；这是作者倡议，不限制 MIT 已授予的商用与再分发权利。详见[声明](AUTHOR_STATEMENT.md)与[许可来源](NOTICE.md)。

## 功能一览

| 功能 | 说明 |
| --- | --- |
| 外设电量 | 已适配 2.4G / HID 设备，以及 Windows 提供电量属性的蓝牙设备；缓存和不可用状态明确显示 |
| XInput 手柄电量 | Windows 提供的空/低/中/满档位；不换算百分比，不参与百分比低电量提醒 |
| 外设配置 | 精确型号的 DPI 档位、回报率及部分灯光控制，写入后按通道读取确认 |
| 键鼠测试 | 按键高亮、点击次数、滚轮、同时按键峰值、鼠标实际输入 Hz；不是精确硬件延迟或键盘回报率测量 |
| 桌面挂件 | 独立选择设备、紧凑模式、尺寸、位置锁定、置顶、背景与数据透明度 |
| 任务栏电量 | 独立选择设备，支持合并为一个常驻图标；悬停查看全部已选设备电量 |
| 提醒与主题 | 低电量阈值及通知测试，浅色/暗色即时切换 |
| 一键诊断与反馈 | 设置内一键导出脱敏诊断 ZIP（序列号与蓝牙 MAC 哈希处理、不含用户名/路径/凭据），自动打开目录并提供「去 GitHub 反馈」入口 |
| 设备库热更新 | 211 条既有设备/协议定义迁入独立 `app/devices.json`；应用内校验 SHA-256 后直接热重载生效（无需重启或重装）；仅加载纯 JSON 数据，检测到复杂私有协议时明确提醒升级主程序 |
| 程序更新提醒 | 设置内「检查更新」与启动后每日最多一次静默检查（有新版仅在设置图标显示红点，不弹窗）；点击「前往下载」跳官网下载页，不自动下载安装 |
| 独立诊断工具 | 独立的只读多品牌深度采集工具，日志仅在本地生成 |

## 下载与运行

解压 `ai-periph-monitor-v1.1.1-portable.zip` 后运行 `无线外设电量监视器-v1.1.1.exe`，也可以直接运行单文件 EXE。[已发布版本](https://github.com/Xueluoa1/ai-periph-monitor/releases)

- 默认启动主界面和托盘；托盘、挂件及设备设置可在界面中管理。
- `--ui` 打开主界面；`--tray` 启动托盘；`--widget` 启动挂件。
- `--debugger` 打开协议调试界面，仅建议了解 HID 协议的开发者使用。
- `--once` 无界面采集一次电量，更新快照和星叙桥接文件后退出。有标准输出时同时打印设备电量。`--bridge-once` 执行相同采集并保持静默。

运行环境：Windows 10/11。此次发布构建环境为 Windows x64、Python 3.14.6；源码使用 Python 标准库、`ctypes` 和 `tkinter`，不需要 hidapi、Pillow 或 pywin32。其他 Python 版本尚未在此次整理中验证。

任务栏新增[合并显示与悬停面板](docs/使用说明-任务栏合并显示.md)，面板紧凑显示并居中对齐常驻图标。

此前新增 5 种任务栏图标样式：底部电量条、圆环进度、电池轮廓、切角铭牌、分段电量条，保留原有方框为默认。浅色/深色实时预览，切换立即生效并保存，适用于独立与合并显示。修复点击左侧导航后侧栏出现黑色外框的问题。详见[图标样式使用说明](docs/使用说明-任务栏图标样式.md)。

## 星叙本地联动（v1.0.4）

星叙启动时可读取 `%LOCALAPPDATA%\Programs\DeviceBatteryViewer\xingxu_bridge_v1.json`（UTF-8）。监视器在保存电量快照、保存偏好以及托盘启动和正常退出时原子更新文件。首次启动前文件可能尚未创建。整个接口通过本地文件和 Win32 窗口消息工作。

- 校验 `schema == "xingxu_periph_bridge_v1"`。顶层包含主程序版本 `app_version`、写入时间 `updated_at`、采集时间 `scanned_at`、低电量阈值 `threshold`、托盘状态 `tray_running`、启动路径 `exe_path` 和设备列表 `devices`。时间为 Unix 秒。打包版启动路径指向 EXE，源码版指向由 Python 运行的 `launcher_main.py`。
- 每项包含 `key`、`name`、`subtitle`、`kind`、`connection`、`level`、`level_label`、`charging`、`full`、`low`、`stale`、`voltage_mv`、`status`、`updated_at`。列表遵从全局隐藏设置。名称按自定义型号、保存的设备名、采集标题的顺序取用。
- `kind` 为 `mouse / keyboard / headset / gamepad / other`，`connection` 为 `2.4G / BT / XInput / HID`。缺少百分比时 `level` 为 `null`，可显示 `level_label` 中的档位或电压。设备时间为最近成功读数的时间，尚无成功读数时为 `null`。`stale` 表示保留的上次读数。托盘退出时 `tray_running` 变为 `false`，设备列表保留。
- 在星叙的顶层窗口调用 `RegisterWindowMessageW("DeviceBatteryBridge_Updated")` 注册通知。收到该消息后重新打开 JSON。监视器通过 `PostMessageW(HWND_BROADCAST, msg, 0, 0)` 投递通知。
- 要刷新或打开主页，先用 `FindWindowW("DeviceBatteryTrayWnd", NULL)` 查找托盘窗口，取得有效句柄后，向该窗口 `PostMessageW(hwnd, msg, 0, 0)`。消息名分别为 `DeviceBatteryTray_RefreshNow` 和 `DeviceBatteryTray_OpenUI`。刷新在后台进行，两次受理的外部请求间隔须超过 5 秒。采集中的重复请求会合并到当前采集。
- 找不到托盘窗口时，星叙可以用桥接文件中的 `exe_path` 启动单次采集。打包版调用 `"<监视器 EXE 路径>" --bridge-once`，源码版调用 `pythonw.exe "<launcher_main.py 路径>" --bridge-once`。等待子进程退出码为 `0` 后重新打开桥接文件即可获取设备列表，包括采集结果为空的情况。若退出码为 `1`，保留上次显示的读数。并发请求共用采集锁，等待采集锁的上限为 60 秒。

## 设备适配范围

支持按型号、USB ID、接口及协议匹配，不是同品牌所有设备的通用驱动。识别品牌图标不代表已支持电量或设置。未知或异常回复不会伪装成有效百分比。

- 11 月 26 日：新增因科特 G23、前行者 S9 系列、迈从 G75 V2 和机械师 M7 Pro 的无线电量查询。日志回放确认惠普 GT98 显示 95%，漫步者 G4 MAX 底座版显示 100%。ATK A9 Ultimate+ 增加身份查询超时后的备用读取路径，DPI 写入仍待实机验证。 [11 月 26 日适配说明](docs/适配说明-20261126.md)
- 11 月 24 日构建包含两批更新。修复迈从 M HUB V3 状态 2 的电量被过滤，以及手动标定未使用选定报文类型的问题。新增 ATK A9 Ultimate+ 匹配身份后的 DPI 读写、HP GT98 精确签名电量查询，以及漫步者 G4 MAX 底座版电量候选查询。新增通道仍待实机回包验证。 新增漫步者 G5 Max、雷柏 VT3S V2、SONiX 共用接口、Hola87 Pro 和 VGN 大师三 1005 接收器的电量读取通道。雷蛇梭鱼 X 新增电压显示，退出临时查询通道后才接受结果。修正蓝牙断开提示，并停止对迈从 AX5 V2 尝试不匹配的查询。 型号、连接方式及测试边界见 [11 月 24 日适配说明](docs/适配说明-20261124.md) 和 [11 月 22 日适配说明](docs/适配说明-20261122.md)。
- 11 月 20 日新增达摩鲨 M3/M3S/M3S Pro、迈从指定无线耳机、18 个内部签名对应的键盘及 M HUB V3 鼠标接收器电量查询；修复共享接收器误识别为 K1 和旧 V3 帧格式。主程序与诊断工具同步更新，新通道仍待实机有效电量回复验证，不新增 DPI、回报率、灯效或 EQ 设置。完整型号及接口限制见[2026-11-20 适配说明](docs/适配说明-20261120.md)。
- 11 月 11 日：达尔优新增内容仅为[协议核对报告](docs/达尔优适配核对-20261111.md)，尚未扩展运行时支持表。
- 新增 ROG 龙鳞 ACE 2 / SPEEDNOVA 8K（0B05:1AD0）和破风 PELTA（0B05:1B84）专用电量查询，主程序、内置调试器和独立诊断工具共用；接口已由日志确认，电量仍待实机回包验证。详见[新增适配说明](docs/适配说明-龙鳞ACE2与破风耳机.md)。
- 新增北通鲲鹏指定 SKU、飞智八爪鱼5/黑武士5 Pro、小鸡旋风2、八位堂指定蓝牙手柄，以及赛睿无线鼠标和 HyperX/赛睿/索尼耳机电量通道；本项目新增设备均待实机验证。详见[手柄与鼠标](docs/适配说明-无线手柄与鼠标.md)和[北通、八位堂与耳机](docs/适配说明-北通八位堂与耳机.md)。
- 新增 G-Wolves、赛睿、HyperX、NZXT、Keychron、Hitscan 的指定无线接收器电量查询，共 57 个 VID/PID 条目（不是 57 个独立型号），均待实机验证；不新增 DPI、回报率、灯效或有线直连适配。详见[无线电量扩展](docs/适配说明-无线电量扩展.md)。
- 新增 XInput 手柄电量档位与全品牌 Windows 蓝牙系统诊断，是否可读取决于系统上报；没有逐一实测全部型号。详见[用户型号核对表](docs/适配核对-用户型号清单.md)。
- 黑爵 AK820 Max Plus / XY 2.4G 键盘（1A2C:8FFF）：新增电量查询，待实机回复验证；不提供充电状态、灯效或回报率控制。共享 ID 不能唯一识别任意配对型号。
- 既有通道包括部分 ROG、ATK/VXE、怒喵、Logitech、Razer、MCHOSE 等设备。
- VXE R1 Pro Max 的此次修正有捕获报文回放依据。
- 小米电竞鼠标 2、VGN V98 电量、达摩鲨 M3 Pro 电量及 GravaStar K1 部分通道仍有待实机验证。
- 多彩 M618XSD、小鸡 G7 Pro 已实现专用电量查询，等待实机回复验证；JBL Smart Tx 已加入识别与诊断采集，尚未实现 USB 电量解码。RK-G98 2.4G 电量和灯效、西伯利亚 K03S 的专用电量协议仍未确认。

完整范围从[设备支持说明](docs/SUPPORT.md)阅读，最新变更见[更新日志](CHANGELOG.md)。自动化测试通过不代表所有设备均已实测。

## 从源码运行

在仓库根目录执行（Python 需包含 Tcl/Tk）：

```powershell
python app/launcher_main.py --ui
python tools/peripheral_diagnostic/peripheral_diagnostic.py --help
```

诊断工具无参数运行会实际读取设备并导出本地日志。详见[诊断说明](tools/peripheral_diagnostic/使用说明与适配指南.md)。

## 构建与验证

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts/run_tests.py
.\.venv\Scripts\python.exe app/build_ui_exe.py
.\.venv\Scripts\python.exe tools/peripheral_diagnostic/build_diagnostic.py
```

输出位于 `release/`。两项构建脚本只构建，不部署或更改自启动。重建可能产生不同的 EXE 哈希；发布文件以附带的 SHA256 校验值为准。

## 项目结构

| 路径 | 用途 |
| --- | --- |
| `app/` | 主程序、HID/蓝牙读取、协议适配、内置设备库 `devices.json`、诊断导出、更新检查、界面与回归测试 |
| `app/brand_assets/`、`app/fonts/` | 离线图标、字体及来源/许可证 |
| `tools/peripheral_diagnostic/` | 统一诊断采集工具、共享脱敏模块 `redaction.py` 及测试 |
| `tools/am_diagnostic/` | 怒喵诊断支持模块及测试 |
| `scripts/` | 独立测试运行入口（`run_tests.py`）与 R2 设备库清单生成脚本（`prepare_library_release.py`） |
| `docs/` | 功能范围、适配说明、发布验证 |

## 本地数据与反馈

程序在本地保存配置和共享读取状态。诊断工具会导出设备资料、原始协议回复及错误信息，不自动上传；原始报文仍可能含设备标识。提交公开 Issue 前请检查并脱敏日志，不要直接公开整份诊断 ZIP。

## 第三方说明

协议参考、品牌标识及字体来源见 [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt)、[品牌素材来源](app/brand_assets/品牌图标来源.md)和[字体许可证](app/fonts/OFL.txt)。品牌商标归各自权利人所有。本项目不是厂商官方工具。

项目代码采用 [MIT 许可证](LICENSE)。上游来源、保留署名及许可范围见 [NOTICE.md](NOTICE.md)，第三方素材继续适用各自条款。
