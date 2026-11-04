<div align="center">

# mr-computer-knows

**Read who you are from your own IME lexicon and browser history.**

Local-only · zero network · read-only · standard library only

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![Network](https://img.shields.io/badge/network-none-brightgreen)
![License](https://img.shields.io/badge/license-MIT-blue)

[中文 README](README.md) · [Privacy](PRIVACY.md) · [Disclaimer](DISCLAIMER.md)

</div>

---

> **Use this on your own computer only.**
> It reads your typing habits and browsing trail — the same capability aimed at
> someone else's machine is surveillance. Using it on a device you do not own or
> without the user's informed consent is explicitly against this project's intent
> and may be illegal where you live.

---

## What it is

1. Reads two **read-only** local sources: the Microsoft Pinyin lexicon
   (`.dat` files) and browser history (SQLite).
2. Turns them into structured text, prefixed with an **analysis protocol** that
   tells a model how to infer a person from behavioural traces.
3. Produces one markdown file. You paste it into any AI, and it writes an essay
   about you.

**The program makes no judgements.** All inference is delegated to the model.
That separation is deliberate: a hard-coded conclusion can't be distinguished
from a template.

Not an MBTI/Big-Five quiz (the data has no sentences), not a monitoring tool,
not a data-recovery tool, and it contains no networking code at all.

## Quick start

Requires Python 3.10+. **No third-party packages.**

```bash
git clone https://github.com/jiangyuan111/mr-computer-knows.git
cd mr-computer-knows
python code/app.py
```

On Windows you can double-click `tools\run.bat` instead.

Command line:

```bash
python code/msime_extract.py -o ime.md          # IME lexicon only (Windows)
python code/browser_extract.py -o browser.md    # browser history only
python code/browser_extract.py --self-test      # synthetic-data self test
```

Build a standalone exe (no Python needed on the target machine):

```bash
python -m pip install pyinstaller
tools\build.bat
# → dist\Computer-TELL-you-who-you-are.exe
```

## What it reads

| Source | Path (Windows) | Fields |
|---|---|---|
| Microsoft Pinyin, learned | `%APPDATA%\Microsoft\InputMethod\Chs\ChsPinyinIH.dat` | term, length, timestamp |
| Microsoft Pinyin, custom | `%APPDATA%\Microsoft\InputMethod\Chs\ChsPinyinUDL.dat` | same |
| Browser history | Chromium `History` / Firefox `places.sqlite` | visit time, host, title, search terms |

It does **not** read chat logs, mail, documents, passwords, cookies, autofill,
bookmarks, or file contents. It writes exactly one file: the markdown you asked for.

## Privacy

- **Read-only.** Files are opened read-only; SQLite is opened as a copy or with
  `mode=ro`.
- **Zero network I/O.** No `requests`, no `urllib.request`, no `http.client`, no
  sockets. `urllib.parse` is used for pure string splitting (URL → host/path) and
  makes no requests. Verify by unplugging the network — everything still works.
- **No intermediate artefacts.** Nothing is cached to disk.
- **No full URLs by default.** Host + title only.
- **No admin rights** required (except the opt-in `--all-users`).

Details: [PRIVACY.md](PRIVACY.md)

## Documentation

The technical documentation is in Chinese (the primary audience):

- [How it works](docs/工作原理.md) — data flow, modules, design trade-offs
- [Microsoft Pinyin format](docs/微软拼音词库格式.md) — reverse-engineered binary layout
- [Analysis methodology](docs/画像分析方法论.md) — where each rule comes from, and what we rejected
- [FAQ](docs/常见问题.md)

## License

[MIT](LICENSE). Provided **as is**, without warranty of any kind.
See [DISCLAIMER.md](DISCLAIMER.md) — it is not boilerplate, please read it.
