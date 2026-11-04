# 更新日志

本文件格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [未发布]

### 变更

- **exe 体积 11.1 MB → 8.3 MB（−25%）**，功能与输出完全不变。
  打包方式从一长串命令行参数改为 `tools/app.spec`，规则写进注释：
  - 排除 `_hashlib`，去掉被 `tempfile → random → hashlib` 间接引入的
    `libcrypto-3.dll`（4.99 MB）——本程序零网络，`hashlib` 有纯 Python 兜底
  - 裁掉 Tk 用不到的 Tcl 数据：时区表 2.1 MB、多语言消息 353 KB、
    82 张编码表只留 7 张、`tcltest` 测试框架（合计 4.4 MB → 0.68 MB）
  - `optimize=2` 编译字节码，去掉 docstring 与 assert，再省 284 KB
- `tools/build.bat` 改为调用该 spec；README 的打包命令同步更新。

## [0.1.0] - 2026-11-04

首个公开版本。

### 新增

- **微软拼音词库解析**：读取 `ChsPinyinIH.dat`（自学习）与 `ChsPinyinUDL.dat`
  （用户自定义），按 60 字节定长记录解析出词条、字长、时间戳、来源类型。
  头部长度与记录对齐采用现场探测，不硬编码。
- **时间戳自适应推断**：用「文件 mtime ≈ 最新词条时间」交叉验证
  `{秒, 毫秒, 0.1 秒, 分钟, 小时} × {1970, 1980, 2000}` 组合，
  命中则采用并标注单位与纪元，失败则退回 Unix 秒并标注"推测"。
- **浏览器历史解析**：支持 Chrome、Edge、Brave、Vivaldi、Chromium、Opera、
  Opera GX、360 极速浏览器、QQ 浏览器、Firefox；macOS 与 Linux 上支持对应版本。
  数据库按「复制副本 → 共享模式打开 → 只读连接」三级降级读取。
- **分析规程（prompt）**：以《用户画像写作守则 · v9》为准。含六个可计算指标
  （回访密度 / 聚散 / 手输率 / 缺席 / 拐点 / 双源交集）、动笔前的强制候选表、
  噪声词条过滤（只能概括、不许引原词）、小标题「第一个字必须是『你』」规则、
  三级提问收尾、27 项交稿机械检查。
  支持 `ime` / `browser` / `all` 三种作用域，单源时自动降级掉算不出来的指标。
- **规程由生成脚本产出**：`tools/gen_prompt_head.py` 从守则源文件逐字切分拼装
  `code/prompt_head.py`，避免 800 行手工转录出错；单文件便携的兜底版在
  `msime_extract.py` 的 `_PROMPT_FALLBACK`，需手工对齐。
- **图形界面**：tkinter 单窗口，两个数据源开关 + 输出路径 + 实时日志；
  采集在子线程执行，界面不阻塞。
- **命令行**：两个采集器均可独立运行，支持 `--days`、`--browser`、`--list`、
  `--self-test`、`--show-url`、`--downloads`、`--no-prompt`、`--json` 等参数。
- **合成数据自测**：`browser_extract.py --self-test` 在临时目录构造假数据库，
  验证解析链路，不接触真实数据。
- **双源拼装**：`_assemble.py` 把两段数据合成一份，规整跨源推理的边界说明。
- **一键打包**：`tools/build.bat` 生成单文件、免安装 Python 的 exe。

### 安全与隐私

- 全部数据文件只读打开，不写回、不移动、不删除
- 零网络调用：不使用 `requests` / `urllib` / `socket`
- 默认不输出完整 URL；`--show-url` 会先丢弃全部 query 参数
- 不在磁盘留存中间结果，不写注册表、不装服务、不开机自启
- 无需管理员权限（`--all-users` 除外，需手动开启）

### 修复

- **Windows 英文系统与 CI 下的中文输出崩溃**：控制台代码页为 cp1252 时，
  Python 默认按它编码 stdout，一打印中文就抛 `UnicodeEncodeError`。
  三个命令行脚本现在在入口把 stdout / stderr 重设为 UTF-8；
  CI 另加 `PYTHONUTF8=1` 与 `PYTHONIOENCODING=utf-8` 双保险。
  复现方式：`PYTHONIOENCODING=cp1252 python code/browser_extract.py --self-test`

### 已知限制

- 词库格式无独立词频字段，无法区分"出现过"与"高频"
- 浏览记录不含停留时长，无法区分"打开过"与"读过"
- 仅支持微软拼音，其他输入法格式未解析
- 输入法部分仅 Windows；macOS / Linux 仅支持浏览器部分
- 分析结论质量取决于所用大语言模型
