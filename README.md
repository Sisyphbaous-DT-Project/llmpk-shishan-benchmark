# 屎山基准 v2 · 阅卷器（LLMPK Shishan Benchmark Grader）

[屎山基准](https://llmpk.shuzhipic.top/) 是一套「只考直觉、不许调用子代理和测试」的模型 debug / 许愿编程能力评测。
这个仓库是它的 **Windows 阅卷器源码**：给一份被改坏的代码库、按统一提示词让模型修，再用隐藏用例打分。

> 只想跑测试的话，直接去 [Releases](../../releases/latest) 下载 **便携版**（内置 Python 运行时，解压即用）。

## 仓库里有什么

| 文件 | 作用 |
|---|---|
| `app.py` | 阅卷器主界面（Tk）+ 流程编排 |
| `grading.py` | 判分逻辑（回归分、用例分、扣分规则） |
| `prompt.py` | 发给模型的固定提示词 |
| `manifest.py` | 题库清单 / 指纹校验 / 报告组装 |
| `report_upload.py` | 成绩自动上传（可关闭）与启动更新提醒 |
| `private/tests/` | 隐藏用例（pytest） |
| `private/dom/` | 用例用到的 DOM 快照 |
| `private/*.json` | 题库清单、基线、回归目录、校验记录 |
| `使用说明.md` | 面向使用者的完整说明（推荐先读） |
| `题目目录.md` / `题目来源与依据.md` | 题目构成与设计依据 |

**不在仓库里**：`runtime/`（585MB 的嵌入式 Python，见 Release 便携包）、`private/reference/`（被测评的题库源码，见 Release 题库包）、`reports/`（本机跑出来的成绩）、`upload-state.json` / `upload.log`（本机上传状态）。

## 怎么跑

### 用便携版（推荐）

1. 从 [Releases](../../releases/latest) 下载 `shishan-testset.zip`（题库 + 阅卷器）或分开下 `shishan-benchmark.zip` + `shishan-grader-portable.zip`
2. 解压，双击 `启动阅卷器.bat`
3. 在界面里选模型、填名称、开跑；跑完自动判分

### 用源码跑

需要 Python 3.12（Windows），依赖见 `private/windows-requirements.lock`：

```bash
python -m pip install -r private/windows-requirements.lock
python launcher.py
```

题库（`private/reference/AstrBot`、`private/reference/AstrNa`）不在仓库里，需要从 Release 的题库包解压到 `private/reference/` 才能跑完整流程。

## 成绩上传与隐私

- 只有「完整跑完 + 填写了模型名称」的报告才会上传，上传的是**脱敏副本**（本机路径、用户名等都会被替换）
- 脱敏后若仍能检测到路径/用户名痕迹，整份报告**不上传**
- 想彻底关掉：把同目录 `upload-settings.json` 改成 `{"enabled": false}`
- 具体规则见 `使用说明.md`

## 许可

- 本仓库**自己的代码**（`app.py`、`grading.py`、`manifest.py`、`prompt.py`、`report_upload.py`、`launcher.py`、`private/tests`、`private/dom` 等）：**MIT**，见 [LICENSE](LICENSE)
- **题库素材**（Release 里的 AstrBot / AstrNa 源码）不是我们的代码：AstrBot 为 **AGPL-3.0**，AstrNa 为其作者所有。仓库不收录这些源码，只在 Release 资产中原样分发用于评测；二次分发请遵守各自的许可证，见 [NOTICE.md](NOTICE.md)

## 相关链接

- 排行榜 / 成绩榜：[llmpk.shuzhipic.top](https://llmpk.shuzhipic.top/)
- 问题反馈：本仓库 Issues
