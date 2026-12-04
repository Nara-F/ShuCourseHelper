# ShuCourseHelper

上海大学（SHU）「本研一体化选课」轻量化桌面 GUI 助手，基于 **Python + pywebview** 构建，使用 **C++ 排课搜索引擎**，通过内嵌 WebView 手动登录并同源调用教务接口。

## 核心功能

1. **内嵌 WebView 手动登录（免逆向 SSO / 免搬运 HttpOnly Cookie）**
   - 在主窗口点击「进入教务」打开 `https://jwxt.shu.edu.cn`。完成登录后可点击「返回课表」，再次进入教务时会保留原页面和登录会话。
   - WebKit 将教务网站数据和站点允许长期保留的 Cookie 保存到课表数据库旁的 `<数据库文件名>.portal` 目录。重启后再次进入教务会打开上次保存的教务首页或选课入口。会话到期或站点仅签发临时 Cookie 时，按教务页提示登录。
2. **课表预览与重叠表现处理**
   - 呈现星期一 ~ 星期日 × 第 1 ~ 13 节课表，展示课程名、班号、教师、周次、想要程度、实时人数与选上概率 `p`。
   - **重叠可视化**：时间重叠的教学班自动并排分列展示并标出 `⚡重叠` 边框；**课程号相同（`kch_id`）的多个候选班**同样视为重叠并标注 `同课号`；错周（如 `1-8周` 与 `9-16周`）则自动识别为 `错周` 不冲突。
3. **辅助爬取与预导入（不实际选课）**
   - 在「导入课程 → 教务搜索」中，可按课程号、课程名、教师、星期、节次或连续节数查询。时间条件可单独使用，也可与关键词组合，并且需要匹配同一上课时段。选择节次范围时匹配与该范围重叠的教学班。较宽的时间搜索可点击「继续搜索」追加结果。
   - 搜索先显示教学班。勾选「查询实时人数明细」后，会在结果显示后限速拉取命中教学班的分档人数（预置 / 培养方案 / 高年级 / 其他 / 总计 / `★`），也可以导入后从主界面刷新明细。
   - 支持扫描教务页当前展开的教学班、导入当前教务已选课、以及离线手动录入 / 示例数据体验。
   - 每个课程导入时均可设置想要程度：**特别想要**、**一般（默认）**、**可灵活丢弃**，导入后也可随时调整。
4. **一轮选课：自动排列建议 + 高可用一键选取**
   - 自动生成**尽可能多的不重叠课程**（极大不冲突集；时间重叠与**同课程号**均视为重叠）。
   - 排序规则：优先包含更多**特别想要**的课程 → 尽可能多的不重叠课程（同总数优先**一般**）→ 按**可行性概率**降序排列。
   - 普通教学班根据人数明细估算选上概率。
     $$p = \frac{\text{总名额} - \text{高年级名额} - \text{预置已选名额}}{\text{培养方案已选人数}}$$
   - 可在「教学班详情」或「手动录入」中标记预制。该标记按教学班保存，概率估算和排列排序均按 100% 计算。取消后恢复按人数明细估算，实际选课结果由教务系统决定。
   - **一键选取**会实时拉取已选课表生成差异预览，并突出提示需要退选的教务预置课程。确认后串行限速执行，提交前只查询目标课程号以刷新教学班标识。
5. **二轮选课模式（已预留）**
   - 顶部一键切换至**二轮选课模式**：隐藏排列建议，完整保留课表预览、重叠可视化、辅助爬取与实时余量概览。

## 运行方式

### 安装 `.deb`

在 Ubuntu 24.04 上可通过 APT 安装对应架构的安装包，随后从应用菜单打开「上大选课助手」。以下以 amd64 为例。

```bash
sudo apt install ./dist/shucoursehelper_1.0.1-1_amd64.deb
```

安装版将课表和教务资料保存到 `${XDG_DATA_HOME:-$HOME/.local/share}/shucoursehelper/`。用 `shucoursehelper --db /完整路径/shucoursehelper.sqlite3` 可以继续使用已有的数据库和同目录下的教务资料。

构建需要 Python 3.11 或更新版本、对应的 Python 开发头文件、支持 C++17 的编译器、`pip`、`setuptools` 和 `dpkg-deb`。在源码目录运行下方命令，产物写入 `dist/`。

```bash
.venv/bin/python packaging/deb/build.py
```

### Linux（GTK3 + WebKitGTK 2.40 或更新版本）

```bash
# 确认系统已安装 GTK3 与 WebKit2GTK（Ubuntu/Debian 通常自带或安装 python3-gi gir1.2-webkit2-4.1）
/usr/bin/python3.12 -m venv --system-site-packages .venv
.venv/bin/pip install -r requirements.txt

# 构建 C++ 排课引擎，需要 g++ 和对应的 Python 开发头文件
.venv/bin/pip install -e .

# 启动桌面 GUI
.venv/bin/python run.py
```

直接从源码运行时，如果 C++ 扩展不可用，应用会使用 Python 排课实现。

### 运行测试

```bash
.venv/bin/pytest -v
```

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
│   ├── gtk_portal.py               # 同一窗口内的 GTK 教务视图
│   └── web/                        # 前端 GUI（index.html / styles.css / app.js）
└── tests/                          # 单元测试套件
```
