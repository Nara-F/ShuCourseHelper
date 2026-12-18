# ShuCourseHelper

上海大学（SHU）「本研一体化选课」轻量化桌面 GUI 助手，基于 **Python + pywebview** 构建，使用 **C++ 排课搜索引擎**，通过内嵌 WebView 手动登录并同源调用教务接口。

[下载最新版本](https://github.com/Nara-F/ShuCourseHelper/releases/latest) · [安装与运行](#安装与运行) · [从源码运行](#从源码运行)

## 核心功能

1. **内嵌 WebView 手动登录（免逆向 SSO / 免搬运 HttpOnly Cookie）**
   - 在主窗口点击「进入教务」打开 `https://jwxt.shu.edu.cn`。完成登录后可点击「返回课表」，再次进入教务时会保留原页面和登录会话。
   - 教务工具栏的「后退」和「前进」按浏览历史切换页面，「教务首页」可直接打开教务入口。
   - 内嵌浏览器将教务网站数据和站点允许长期保留的 Cookie 保存到课表数据库旁的 `<数据库文件名>.portal` 目录。重启后再次进入教务会打开上次保存的教务首页或选课入口。会话到期或站点仅签发临时 Cookie 时，按教务页提示登录。
2. **课表预览与重叠表现处理**
   - 呈现星期一 ~ 星期日 × 第 1 ~ 13 节课表，展示课程名、班号、教师、周次、想要程度、实时人数与选上概率 `p`。
   - **重叠可视化**：同一天节次相交的教学班合为一张叠卡，点击可比较各班的教师、节次、周次和选上概率，并进入教学班详情。同周同节次标为「重叠」，节次相同但周次错开时标为「错周」。同课程号的候选班另有「同课号」标记。
3. **辅助爬取与预导入（不实际选课）**
   - 在「导入课程 → 教务搜索」中，可按课程号、课程名、教师、星期、节次或连续节数查询。时间条件可单独使用，也可与关键词组合，并且需要匹配同一上课时段。选择节次范围时匹配与该范围重叠的教学班。支持**一键排除早八（第 1–2 节）**，并可开启**减少冲突**优先展示无冲突教学班、在分割线下按冲突由少到多排序。较宽的时间搜索可点击「继续搜索」追加结果。
   - 搜索先显示教学班。勾选「查询实时人数明细」后，会在结果显示后限速拉取命中教学班的分档人数（预置 / 培养方案 / 高年级 / 其他 / 总计 / `★`），也可以导入后从主界面刷新明细。
   - 支持扫描教务页当前展开的教学班、导入当前教务已选课、以及离线手动录入 / 示例数据体验。
   - 每个课程导入时均可设置想要程度：**特别想要**、**一般（默认）**、**可灵活丢弃**，导入后也可随时调整。
4. **一轮选课：自动排列建议 + 高可用一键选取**
   - 自动生成**尽可能多的不重叠课程**（极大不冲突集；时间重叠与**同课程号**均视为重叠）。
   - 在「排列建议」中可切换推荐策略，重启后会记住上次选择。
     - **综合排序（默认）**依次比较「特别想要」门数、总门数、「一般」门数和联合选上概率。
     - **全选概率最高**优先比较方案内所有课程的联合选上概率（各门课的估算概率相乘）。
     - **稳选更多**优先比较单门估算概率达到 80% 的课程门数，门数相同时比较预计选中门数（各门课的估算概率相加）。
   - 普通教学班根据人数明细估算选上概率。
     $$p = \frac{\text{总名额} - \text{高年级名额} - \text{预置已选名额}}{\text{培养方案已选人数}}$$
   - 在「教学班详情」或「手动录入」可为每个教学班选择概率估算档位。**培养方案**默认使用上式。**高年级**先从总名额扣除预置已选人数，剩余名额足以覆盖高年级已选人数时为 100%，否则以剩余名额除以高年级已选人数（最低为 0%）。**预制**按 100% 估算。
   - 支持**多排列方案 Diff 预览**：可勾选任意两个及以上排列方案（或一键对比前 2 / 3 个方案），在对比弹窗中横向查看核心指标差值、**同课号换班**、**方案增减课程**与**早八统计**，也可将多方案差异直接叠加上色预览在主课表上。
   - **一键选取**会实时拉取已选课表生成差异预览，并突出提示需要退选的教务预置课程。确认后串行限速执行，提交前只查询目标课程号以刷新教学班标识。
5. **二轮选课与高性能高可用定时抢课**
   - 顶部一键切换至**二轮选课模式**：保留课表预览、重叠可视化、多方案 Diff 对比与教务检索，取消概率计算（默认按 100% 处理）。
   - **主站故障自动切换**。二轮模式下，教务接口发生网络故障、请求超时、HTTP 404、408、5xx 或返回明确的维护页时，先只读复查主站已选课表。复查也出现服务故障时，才会尝试在原教务窗口打开 [BYXK 备链](https://byxk.shu.edu.cn/)。沿用学校统一认证，查询在备链重试一次。校时失败和 WebView 本地脚本超时不会单独触发切换。登录过期、验证码、限流和未到选课时间仍按原保护规则处理。
   - 等待备链期间定时任务暂停提交，可手动取消。切换后，定时任务先核对账号、学期、轮次和已选课表，刷新剩余教学班标识。已生效的操作跳过，无法确认时停止并提示核对。统一认证需要人工介入时，请进入教务并从菜单打开「本研一体化选课」。
   - **先行导入已选课程**：工作台内置「一键导入已选」同步教务中当前全部已选课程（已选课程即便已满也可正常保留并参与排课）。
   - **未满课程筛选**：教务搜索默认开启「隐藏已满课程」，且二轮仅允许勾选导入未满教学班；支持按课程号快速「刷新余量」。
   - **推荐方案排序**：仅保留按可选课程数从高到低排列（同门数时按想要程度与学分次序区分）。
   - **定时高性能高可用抢课**：点击「开始抢课」或在任意方案上点击「定时抢课」，选定目标方案与精确到秒的开抢时间：
     - 等待期间每隔 42–48 秒通过只读已选课表查询检查会话，临近预热时跳过检查。保活失败时显示原因，明确提示登录失效时请进入教务重新登录并打开选课页。开抢前 12 秒限速预热校对已选课表并预刷新 `do_jxb_id` / `xkkz_id`。
     - 到点后在 WebView 内以默认 2 并发（可调 1–4）与随机错峰抖动执行退课与无冲突新课抢入，退课成功后快速接力选入冲突新课；波内一旦命中未开放、429/403 限流或风控信号即刻截断同波剩余排队请求。
     - 针对尚未开放、404、502/503/504、HTML 拥堵页、429/403 限流与超时：未开放或连续拥堵时自动切入**单探针低负载探测模式**（有界随机退避），开放/恢复瞬间自动恢复并发补齐；遇到验证码/安全拦截、连续限流/403、连续校验拦截或登录态连续失效时自动**风控熔断停止**以保护账号；支持超时后实时课表状态自愈校对，以及新课已满失败时自动尝试回滚对应已退原课。

## 安装与运行

| 平台 | 界面和教务视图 | 分发格式 |
| --- | --- | --- |
| Debian 12+、Ubuntu 24.04+ 等 APT 系发行版 | GTK 3 + WebKitGTK 2.40+（4.1 接口） | `.deb` |
| Arch Linux 及兼容发行版 | GTK 3 + WebKitGTK 2.40+（4.1 接口） | `.pkg.tar.zst` |
| Windows 10 / 11 x64 | WinForms + Microsoft Edge WebView2 | 解压运行的 ZIP |

### 检查更新和自动更新

点击左上角应用名旁的版本号，可检查 GitHub 正式版并选择「下载并在退出后安装」。安装版启动时会在后台检查更新，开启「自动下载新版本并在退出后安装」后可自动升级。源码运行仅提供版本检查和发布页入口。

安装前会校验发布包大小和 SHA-256。正常退出后才会安装，仍有选退课任务时跳过本次安装。Linux 通过 `pkexec` 请求系统授权并由 APT 或 pacman 安装，需要可用的 Polkit 认证代理。Windows 便携版需要解压目录可写。下次启动时使用新版本。

### Debian / Ubuntu

已有安装包时，在安装包所在目录运行下列命令，文件名按实际版本和架构替换。

```bash
sudo apt install ./shucoursehelper_1.4.1-1_amd64.deb
```

### Arch Linux

已有安装包时运行 `sudo pacman -U ./shucoursehelper-1.4.1-1-x86_64.pkg.tar.zst`。也可以在源码仓库根目录直接构建并安装。请用普通用户运行 `makepkg`，它会调用 pacman 安装依赖。

```bash
sudo pacman -S --needed base-devel
(cd packaging/arch && makepkg -si)
```

PKGBUILD 使用当前仓库的源码和 [Arch Extra 中的 python-pywebview](https://archlinux.org/packages/extra/any/python-pywebview/)，需要保留仓库目录结构。两种 Linux 安装包均提供应用菜单「上大选课助手」和 `shucoursehelper` 命令。

### Windows

需要 .NET Framework 4.8 和 [Microsoft Edge WebView2 Evergreen Runtime](https://developer.microsoft.com/zh-cn/microsoft-edge/webview2/)。解压整个 `ShuCourseHelper-1.4.1-windows-x64.zip`，保留 `_internal` 目录，双击 `ShuCourseHelper.exe` 启动。使用 ZIP 版无需安装 Python。

### 数据位置

- Linux 默认使用 `${XDG_DATA_HOME:-$HOME/.local/share}/shucoursehelper/shucoursehelper.sqlite3`。
- Windows 默认使用 `%LOCALAPPDATA%\ShuCourseHelper\shucoursehelper.sqlite3`。
- 已有源码目录中的 `data/shucoursehelper.sqlite3` 会在从该目录运行源码时继续使用。可用 `--db` 指定其他数据库，例如 `shucoursehelper --db "/home/me/课表.sqlite3"` 或 `.\ShuCourseHelper.exe --db "D:\课表.sqlite3"`。
- `<数据库文件名>.portal` 随数据库保存在同一目录，包含浏览器会话资料，请勿共享。跨系统迁移时先关闭应用，复制 SQLite 文件，在新系统重新登录教务。

## 从源码运行

需要 Python 3.10+，建议 Windows 使用 64 位 Python 3.12。以下命令均从仓库根目录运行。

### Linux

先按发行版安装系统依赖。

```bash
# Debian / Ubuntu
sudo apt install python3-venv python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 ca-certificates

# Arch
sudo pacman -S --needed python python-pip python-gobject gtk3 webkit2gtk-4.1 ca-certificates
```

使用系统 Python 创建虚拟环境，确保能导入系统提供的 `gi`。如果升级系统 Python 后出现 `_gi` 导入错误，请用当前 `/usr/bin/python3` 在新目录重建虚拟环境。

```bash
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run.py
```

### Windows（PowerShell）

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

两端都支持 `python -m shucoursehelper`、`--db` 和 `--debug`。以上步骤可直接使用 Python 排课。要启用 C++17 排课引擎，在虚拟环境内运行 `python -m pip install -e .`。Debian / Ubuntu 需要 `g++ python3-dev`，Arch 需要 `base-devel`，Windows 需要 Visual Studio Build Tools 的「使用 C++ 的桌面开发」组件。未能加载扩展时会自动使用 Python 实现。

### 构建分发包

Debian / Ubuntu 构建需要 Python 3.11+，使用前面创建的虚拟环境。输出在 `dist/`。

```bash
sudo apt install g++ python3-dev dpkg
.venv/bin/python -m pip install setuptools wheel
.venv/bin/python packaging/deb/build.py
```

Arch 构建可在 `packaging/arch/` 目录执行 `makepkg -s`，默认输出到该目录。Windows 在 x64 Python 3.12 环境构建，输出在 `dist\`。

```powershell
.\.venv\Scripts\python.exe -m pip install -r packaging/windows/requirements.txt
.\.venv\Scripts\python.exe packaging\windows\build.py
```

### 运行测试

激活虚拟环境后运行 `python -m pip install -e ".[dev]"` 和 `python -m pytest -q`。JavaScript 测试使用 Node.js，缺少时自动跳过。

桌面测试会打开真实窗口和本地模拟教务页，验证视图切换、脚本调用和会话隔离，无需登录教务。Linux 可运行 `SHU_DESKTOP_TEST=1 python -m pytest tests/test_desktop.py`，无显示器时可在 `python` 前加 `xvfb-run -a`。Windows PowerShell 下先运行 `$env:SHU_DESKTOP_TEST = "1"`，再运行 `python -m pytest tests/test_desktop.py`。

## 项目结构

```text
ShuCourseHelper/
├── run.py                          # 启动入口
├── shucoursehelper/
│   ├── models.py                   # 课程、时间段、分档明细与想要程度模型
│   ├── schedule_parser.py          # 上海大学上课时间解析与冲突检测（含同课号重叠）
│   ├── probability.py              # 选上概率公式计算
│   ├── recommender.py              # 极大不冲突排列生成、排序与 Python 搜索实现
│   ├── _recommender_native.cpp     # C++17 排课搜索
│   ├── storage.py                  # SQLite 本地持久化
│   ├── shu_bridge.py               # 教务 WebView 同源桥接（检索/明细/退课/选课）
│   ├── api.py                      # pywebview 前后端交互 API（含高可用一键应用）
│   ├── app.py                      # 单窗口 pywebview 桌面启动器
│   ├── portal.py                   # 教务入口记忆与界面线程调度
│   ├── gtk_portal.py               # Linux 的 GTK / WebKitGTK 教务视图
│   ├── windows_portal.py           # Windows 的 WinForms / WebView2 教务视图
│   └── web/                        # 前端 GUI（index.html / styles.css / app.js）
├── packaging/                      # Debian、Arch 与 Windows 打包脚本
└── tests/                          # 单元测试套件
```
