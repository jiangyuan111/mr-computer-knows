# 贡献指南

感谢你愿意花时间。这个项目的门槛不高，但有几条红线不能碰。

---

## 四条红线

不满足其中任何一条的 PR 会被直接关闭，不看代码质量：

1. **不引入第三方依赖**
   纯标准库是这个项目能被信任的前提——没有 `pip install`，就没有依赖投毒面。
   需要某个功能就自己写，写不动就在 Issue 里讨论。

2. **不引入任何网络 I/O**
   `requests`、`urllib.request`、`http.client`、`socket`、`webbrowser` 打开外链……
   一律不接受。包括"只检查一下更新"这种。
   例外：`urllib.parse` 是纯字符串解析（拆 URL 用），可以用。

   想自检：`python -m compileall -q code` 之后，
   `grep -rn "urllib.request\|http.client\|socket\|requests" code/`。

3. **不扩大数据读取范围**
   读哪些文件写在 [PRIVACY.md](PRIVACY.md) 里，那是承诺。要读新文件，
   先改文档、在 PR 里说明必要性，并接受可能被拒。

4. **不对用户数据做写操作**
   只读是设计核心。任何写原始数据的改动都需要极强理由——目前没有过。

---

## 欢迎的贡献

- **支持新的浏览器**（Chromium 系加一行就行，见 `_chromium_roots()`）
- **适配新的输入法**（搜狗 / QQ 拼音的格式解析是很好的独立模块）
- **改进 prompt 的设计**（这是最需要经验的部分，见下）
- **修 bug**、补文档、补测试用例、改进错误提示
- **翻译**（目前有中英两份 README，其他语言欢迎）

---

## 开发环境

```bash
git clone https://github.com/jiangyuan111/mr-computer-knows.git
cd mr-computer-knows

python --version          # 需要 3.10+
python -m compileall -q code
python code/browser_extract.py --self-test
```

不需要虚拟环境——没有依赖。

---

## 代码约定

### 风格

- 遵循 PEP 8 的**精神**，不追求机械合规
- 类型标注尽量写（`list[str]`、`Path`、`str | None`），项目按 3.10+ 写
- **注释和文档字符串用中文**。这个工具的主要读者是中文用户，
  用中文写能减少理解成本。变量名、函数名用英文
- 注释解释**为什么**，不解释**是什么**。`# 递增计数器` 这种注释不要

### 结构

- 规程的**源文件**是 `docs/写作守则.md`。`code/prompt_head.py` 是它的生成物，
  **不要直接编辑生成物**——下次重新生成会覆盖
- 两个采集器各自独立可运行，不要互相 import
- GUI（`app.py`）只负责调度和展示，不包含解析逻辑

### 改 prompt

最难的部分。改之前请先读[画像分析方法论](docs/画像分析方法论.md)，记住三条最硬的判据：

- **第一个字** —— 小标题必须以「你」开头。遮住前两个字句子还完整，说明那是时间戳
- **打乱重排** —— 全篇标题打乱后必须读不通。读得通就是在罗列
- **1200–1650** —— 总字数是硬约束，优先级高于任何单条规则

改法：

```bash
# 1. 改源文件
#    docs/写作守则.md
# 2. 重新生成（会自动校验「守则原文一字未改」）
python tools/gen_prompt_head.py
# 3. 跑自测
python code/browser_extract.py --self-test
```

**还有两处要手工对齐**，它们不参与生成，是为了让单个 `.py` 能被单独拷走：

| 文件 | 常量 |
|---|---|
| `code/msime_extract.py` | `_PROMPT_FALLBACK`（词库单源） |
| `code/browser_extract.py` | `_PROMPT_FALLBACK`（浏览器单源） |

改完请在 PR 里附一份**实际输出对比**（用虚构数据跑，不要贴你真实的产物）。

---

## 测试

提交前至少跑通这两条：

```bash
python -m compileall -q code
python code/browser_extract.py --self-test
```

`--self-test` 在临时目录里构造合成的浏览器数据库，**完全不碰真实数据**，
也不读你的词库。它是安全的。

如果改动了输入法解析，请说明你在哪个 Windows 版本、哪个月份的词库上验证过，
以及记录数是否与文件长度自洽（`头部 + 条数 × 60 == 文件大小`）。

---

## 提交与 PR

### commit message

用简短的祈使句，前缀标明类型：

```
feat: 支持 360 安全浏览器
fix: 词库头部长度探测在空文件上崩溃
docs: 补 macOS 上 tkinter 的安装说明
refactor: 把 n-gram 提取从 build_md 里拆出来
test: 给 Firefox 的 profile 发现加用例
```

### PR 描述里请写

1. 解决什么问题（不是"改了什么"，是"为什么改"）
2. 怎么验证的（命令、环境、结果）
3. 是否触及四条红线（动了就说明理由）
4. 截图或输出片段（**虚构数据**，不要贴真实产物）

### 请不要

- 大改代码风格但不改功能的 PR（增加 review 成本，收益为零）
- 在 PR 里加入个人数据、日志、产物
- 一次 PR 混三件不相关的事

---

## 行为准则

技术讨论可以尖锐，但请对事不对人。具体见
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

---

## 关于隐私的自我要求

贡献者在调试时**必然**会看到自己的真实数据。请守住两条：

1. 提交的截图、日志、产物片段，一律先用虚构数据复现
2. 不要在 Issue 里贴真实的词库内容或浏览记录

如果不小心贴了，立刻编辑或删除——公开过的内容会被搜索引擎和爬虫留很久。
