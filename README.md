<div align="center">

# mr-computer-knows

**从你自己电脑上的输入法词库和浏览器历史，读出一个人的样子。**

本地读取 · 零联网 · 只读不写 · 纯标准库 · 产物是一份可以直接喂给 AI 的 markdown

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Network](https://img.shields.io/badge/network-none-brightgreen)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)
![License](https://img.shields.io/badge/license-MIT-blue)

[快速开始](#五分钟跑起来) · [它会读到什么](#它会读什么不会读什么) · [隐私设计](PRIVACY.md) · [免责声明](DISCLAIMER.md) · [工作原理](docs/工作原理.md) · [常见问题](docs/常见问题.md)

</div>

---

> ### 先读这段
>
> 这个工具**只应该用在你自己的电脑上**。
>
> 它读取的是你的输入习惯和浏览轨迹——也就是说，它能读出一个人最近在学什么、
> 在焦虑什么、在为什么事反复搜索。同一份能力用在别人身上就是监视。
> 项目明确反对把它用于监控员工、子女、伴侣或任何未被告知的人。
>
> 另外：程序本身不联网，但**你把生成的 md 贴进在线 AI，等于把这份材料交给了
> 那家服务商**。这一步的风险由你判断，见 [DISCLAIMER.md](DISCLAIMER.md)。

---

## 这是什么

三句话说完：

1. 从本机两个只读数据源取出**行为痕迹**（微软拼音词库、浏览器历史）
2. 转成结构化文本，前面附一份「怎么从痕迹推断一个人」的**分析规程**
3. 合成一份 markdown，你把它贴给任意 AI，得到一篇关于你自己的文章

**程序自己不做任何判断。** 判断交给 AI，这是刻意的分工——因为「结论」这种东西
一旦由程序写死，你就没法知道它是从数据来的还是从模板来的。

### 它不是什么

- ❌ 不是人格测评。不输出 MBTI，不输出大五人格分数（材料不支持，见[方法论](docs/画像分析方法论.md)）
- ❌ 不是监控软件。没有远程上报、没有隐藏进程、没有开机自启
- ❌ 不是数据恢复工具。只读现有文件，不做任何修复或写入
- ❌ 不是"上传分析"服务。整个项目没有一行发起网络请求的代码

---

## 效果长什么样

产物是一篇文章，不是一张表。小标题由**数据密度**决定——哪里记录得最密集，
哪里就是一节。每节后面跟一段写"当时"的文字，和一句评价或提问，最后把话筒
交回给你。

看虚构示例：[`examples/示例输出-虚构人物.md`](examples/示例输出-虚构人物.md)

> 那份示例里的人物是编的，用来展示输出形态。真实产物会包含你自己电脑上的
> 具体词句和域名，**不要公开分享**。

---

## 五分钟跑起来

### 你需要

| 项 | 要求 | 说明 |
|---|---|---|
| 操作系统 | Windows 10/11（推荐）<br>macOS / Linux（仅浏览器部分） | 输入法是 Windows 独有的 |
| Python | 3.10 或更高 | [python.org](https://www.python.org/downloads/) 下载，安装时勾选 `Add python.exe to PATH` 和 `tcl/tk and IDLE` |
| 第三方库 | **一个都不需要** | 纯标准库，不用 `pip install` 任何东西 |
| 网络 | 运行程序时不需要 | 只有把 md 交给在线 AI 那一步才需要 |

### 方式一：源码直接跑（推荐先试这个）

```bash
git clone https://github.com/jiangyuan111/mr-computer-knows.git
cd mr-computer-knows
python code/app.py
```

Windows 上也可以直接双击 **`tools\run.bat`**，它会自动找 Python 并启动界面。

界面长这样：两个开关（输入法记录 / 浏览器记录）+ 一个「生成 MD」按钮。
两个开关都打开，点一下，5–10 秒后 `输出\画像.md` 就出来了。

> **没有图形界面怎么办**（远程服务器、Python 缺 tkinter）：
> 直接用命令行，功能完全一样，见方式三。

### 方式二：打包成单个 exe

想把工具给一台**没装 Python** 的电脑用：

```bat
:: 先装打包工具（只需一次）
python -m pip install pyinstaller

:: 然后执行下面任意一种
tools\build.bat
```

或者不用脚本，手写命令（cmd 里一行）：

```bat
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build tools\app.spec
```

产物在 `dist\Computer-TELL-you-who-you-are.exe`（约 8.3 MB，自带 Python 运行时）。

体积已经做过一轮优化，规则都写在 `tools/app.spec` 的注释里：排除被间接引入的
OpenSSL 库（5 MB）、裁掉 Tk 用不到的 Tcl 时区表与编码表、优化字节码。
不用这个 spec、自己手写命令行参数的话，产物会回到 11 MB 左右。

注意事项：

- 只支持 **64 位** Windows（用 64 位 Python 打包的）
- 未签名，首次运行会被 SmartScreen 拦一次：点「更多信息」→「仍要运行」
- 部分杀毒软件会启发式误报 PyInstaller 产物。源码全在这里，可以自己看、自己打包
- 每次启动会解包到 `%TEMP%\_MEIxxxx`（约 19 MB），正常退出自动删除

### 方式三：命令行（无界面，适合脚本化）

```bash
# 只导输入法词库
python code/msime_extract.py -o 词库.md

# 只导浏览器历史
python code/browser_extract.py -o 浏览.md

# 两个都导，再拼成一份
python code/msime_extract.py -o 完整.md
python code/browser_extract.py --no-prompt -o 浏览器段.md
python code/_assemble.py 完整.md 浏览器段.md
```

常用参数：

| 参数 | 作用 |
|---|---|
| `-o 文件名` | 输出路径 |
| `--no-prompt` | 只输出数据部分，不带分析规程 |
| `--json` | 额外存一份 JSON（词库支持 `--json` 开关，浏览器支持 `--json [路径]`） |
| `--days 30` | 浏览器只取最近 30 天 |
| `--browser Edge,Chrome` | 只采集指定浏览器 |
| `--show-url` | 额外输出去掉 query 的 URL 路径 |
| `--list` | 只列出发现了哪些浏览器库，不读内容 |
| `--self-test` | 用合成数据自测，**完全不碰真实数据** |
| `--all-users` | 词库扫所有用户（需要管理员权限） |

### 出问题了

| 现象 | 原因 | 解决 |
|---|---|---|
| 提示找不到 Python | 没装或没进 PATH | 重装并勾选 `Add python.exe to PATH` |
| 界面不出来 / 报 `No module named tkinter` | Python 缺 tcl/tk | 装完整版 Python，不要用某些精简发行版 |
| `未找到任何微软输入法词库文件` | 自学习没开，或没用微软拼音 | 见[常见问题](docs/常见问题.md)第二节 |
| 词库只有几十条 | 新系统 / 不常用中文输入 | 正常，数据会随使用增长 |
| 生成很慢 | 浏览记录特别多 | 加 `--days 30` 缩小范围 |

更多问题：[`docs/常见问题.md`](docs/常见问题.md)

---

## 它会读什么、不会读什么

**只读下面这几个文件，别的一概不碰。**

| 数据源 | 路径（Windows） | 读什么 |
|---|---|---|
| 微软拼音 · 自学习 | `%APPDATA%\Microsoft\InputMethod\Chs\ChsPinyinIH.dat` | 词条、字长、时间戳 |
| 微软拼音 · 自定义 | `%APPDATA%\Microsoft\InputMethod\Chs\ChsPinyinUDL.dat` | 同上 |
| 浏览器历史 | `%LOCALAPPDATA%\...\User Data\<profile>\History`（Chromium 系）<br>`%APPDATA%\Mozilla\Firefox\Profiles\*\places.sqlite`（Firefox） | 访问时间、域名、页面标题、搜索词 |

### 不会读的东西

- ❌ 聊天记录、微信 / QQ 数据库
- ❌ 邮件、文档、桌面文件、任何个人文件内容
- ❌ 密码、Cookie、Local Storage、表单自动填充、书签
- ❌ 下载的文件本身（`--downloads` 只输出文件名列表，不读内容）
- ❌ 屏幕、键盘输入实时监听（不是键盘记录器，只读已有的词库文件）

### 写入的东西

只有一个：你指定的那份 `.md`。源码模式下会自动建一个 `输出\` 目录。
不写注册表、不写系统目录、不改原始数据、不装服务、不开机自启。

---

## 隐私设计

六条硬约束，都是代码层面能验证的：

1. **只读**——所有数据文件以只读方式打开，浏览器的 SQLite 用的是
   `mode=ro` 连接或副本，不会回写。
2. **零网络 I/O**——全项目没有 `requests`、没有 `urllib.request`、没有 `http.client`、
   没有 socket 连接。唯一涉及 `urllib` 的地方是 `urllib.parse`，它只做字符串切分
   （把 URL 拆成域名和路径），不发任何请求。想验证：断网运行，功能完全一样。
3. **不留中间产物**——采集结果只存在于内存和那份最终 md 里，不在磁盘上留缓存。
4. **默认不输出完整 URL**——只保留域名和标题。`--show-url` 也会先丢掉所有 query 参数。
5. **可自证**——`browser_extract.py --self-test` 在临时目录里造合成数据跑一遍，
   证明解析逻辑不依赖你的真实数据。
6. **产物归宿由你决定**——程序不发送、不备份、不上传。删掉文件就是彻底删除。

完整说明：[`PRIVACY.md`](PRIVACY.md)

---

## 产物结构

```markdown
# 用户画像分析任务      ← 分析规程：角色、方法、正反例、禁令、输出规格
---

# 第一部分：输入法词库   ← 词条统计、时间分布、主动添加 vs 自学习、主题聚类
---

# 第二部分：浏览器历史   ← 站点排行、搜索词、时间分布、主题 n-gram
```

前面告诉 AI **怎么分析**，后面是**分析什么**。一次读完就能干活。

---

## 项目结构

```
mr-computer-knows/
├── code/
│   ├── prompt_head.py        分析规程（生成物，勿手改）
│   ├── msime_extract.py      微软拼音词库解析 → md
│   ├── browser_extract.py    浏览器历史解析 → md（含自测）
│   ├── app.py                图形界面 + 打包后的内部命令分发
│   └── _assemble.py          双源拼装（命令行用）
├── docs/
│   ├── 写作守则.md            ★ 规程源文件。改分析规则改这里
│   ├── 工作原理.md            数据流、模块职责、设计取舍
│   ├── 微软拼音词库格式.md     二进制格式实测笔记（含失败记录）
│   ├── 画像分析方法论.md       每条规则从哪来、拒绝了什么
│   └── 常见问题.md
├── examples/
│   └── 示例输出-虚构人物.md    虚构人物的示例产物
├── tools/
│   ├── run.bat               源码启动器（自动找 Python）
│   ├── build.bat             一键打包 exe
│   ├── gen_prompt_head.py    从守则源文件生成 prompt_head.py
│   └── ci_checks.py          依赖与网络调用的静态检查（CI 里跑）
├── PRIVACY.md
├── DISCLAIMER.md
├── SECURITY.md
├── CONTRIBUTING.md
├── CHANGELOG.md
└── LICENSE
```

---

## 开发

```bash
# 语法检查
python -m compileall -q code

# 浏览器解析自测（合成数据，不碰真实数据）
python code/browser_extract.py --self-test

# 列一下本机发现了哪些浏览器库（不读内容）
python code/browser_extract.py --list
```

改动约定（详见 [CONTRIBUTING.md](CONTRIBUTING.md)）：

- **不引入第三方依赖**。纯标准库是这项目能被信任的前提之一
- **不引入网络调用**。任何 `requests` / `urllib` / `socket` PR 都会被拒
- **不写入用户数据**。新增任何写操作都需要说明理由
- **改 prompt 改 `docs/写作守则.md`**，改完跑 `tools/gen_prompt_head.py` 重新生成

---

## 已知限制

诚实地列在这里，因为这些也是 prompt 里要求 AI 交代的东西：

1. **词库没有词频**。出现 ≠ 高频。产物明确禁止暗示频次
2. **浏览记录没有停留时长**。打开 ≠ 读过。这条最容易被 AI 越过
3. **两个源的时间窗常常不可比**。词库能追溯数年，浏览器往往只有几十天
4. **词库时间戳是反推的**。部分机器上无法交叉验证，会标注「推测」
5. **只支持微软拼音**。搜狗 / QQ 拼音 / 百度输入法不解析
6. **结论质量取决于你用的模型**。弱模型会编，强模型会说"看不出来"
7. **不做人格量表**。材料里没有句子，做出来的是空话

---

## 免责声明

使用本软件即表示你已知悉并同意：

- 本软件按 **「现状（AS IS）」** 提供，不附带任何明示或默示担保
- 请**仅用于你自己的设备和你自己的数据**。用于他人设备前必须取得该设备
  所有者或使用者的明确知情同意
- 生成的 md **包含敏感个人信息**，请自行评估分享、上传给第三方 AI 服务、
  或提交到任何平台的风险与后果
- 数据分析结论由你使用的 AI 模型产出，**可能不准确、片面甚至冒犯**，
  不构成任何专业建议（法律、医疗、心理、就业或其他）
- 因使用本软件产生的任何直接或间接损失，作者与贡献者不承担责任
- 本软件与微软、Google、Mozilla 等公司无任何关联，相关名称与商标归各自所有者

完整条款见 [`DISCLAIMER.md`](DISCLAIMER.md)，隐私细节见 [`PRIVACY.md`](PRIVACY.md)。

**如果你是未成年人的监护人，请不要用它去"了解"孩子——这类工具在这个场景下
的伤害远大于收益。**

---

## 致谢

分析规程的设计参考了 `saxenauts/persona`、PersonaMem（COLM 2025）、
Meta 的 Chain-of-Verification、`ginger_wechat_portrait`、LangGPT 以及
Gosling 的《Snoop》等一系列工作与经验，具体的取舍记录在
[画像分析方法论](docs/画像分析方法论.md) 里，包括**明确拒绝了什么**。

微软拼音 UDL 格式的解析参考了 `nopdan/rose` 的公开实现。

---

## License

[MIT](LICENSE)
