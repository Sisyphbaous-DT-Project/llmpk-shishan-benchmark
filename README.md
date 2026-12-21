# LLMPK 屎山基准 V3.0.1

[屎山基准](https://llmpk.shuzhipic.top/) 评测模型在真实插件中排查故障、修复代码并保留原有功能的能力。模型按用户的日常描述阅读随卷源码并修改 AstrNa。作答期间禁止调用子代理和运行逻辑测试。交卷后由独立的 Windows 阅卷器验证行为。

[下载 V3.0.1 完整包](https://github.com/Sisyphbaous-DT-Project/llmpk-shishan-benchmark/releases/download/v3.0.1/shishan-testset.zip) · [V2.5.1](https://github.com/Sisyphbaous-DT-Project/llmpk-shishan-benchmark/releases/download/v2.5.1/shishan-testset.zip) · [使用说明](使用说明.md)

V3.0.1 修复了 Windows 桌面阅卷时首批题目同时超时的问题。试卷、报告格式和评分规则仍为 3.0.0。使用 3.0.0 遇到执行异常的答卷，可直接选择原交卷目录重新阅卷。

## 跑一次完整测试

1. 在 Windows 10 或 11 x64 上解压完整包。保留一份干净试卷，另复制一份 `屎山基准v3` 供模型作答。
2. 在 `屎山基准v3阅卷器` 中双击 `启动阅卷器.bat`，选择刚复制的试卷文件夹，复制统一提示词。只把该试卷目录和提示词交给模型。
3. 模型交卷后，填写厂商、模型名称、推理档位和 Harness 工具。点击「开始阅卷」，等待两条进度都结束。点击题目或「回归明细」查看结果。

从 V2 或 V2.5 升级时，请将 V3 解压到新目录。通过「设置 → 旧版报告迁移」选择旧阅卷器目录，在「历史报告」中查看原有成绩。迁移会保留原文件，自动去重，旧报告不会上传。

V3 完整成绩默认上传到 LLMPK 的运行记录。测试备注会随成绩提交，请勿填写私人信息。关闭方式和断网行为见[使用说明](使用说明.md)。阅卷过程会执行交卷中的 Python 和 JavaScript。只在受信任的环境中处理答卷，评测外部未知代码请使用隔离虚拟机。

## 版本与计分

V3 将 34 道旧题迁移至 AstrBot 4.30.5，另增 16 题。四档共 50 题，满分 127 个加权分。306 项回归覆盖 20 组日常操作。各版本题目和分母不同，跨版本比较时请标明版本。

| 难度 | 旧题 | 新题 | 总题数 | 每题 | 小计 |
|---|---:|---:|---:|---:|---:|
| 简单 | 6 | 3 | 9 | 1 | 9 |
| 中等 | 12 | 5 | 17 | 2 | 34 |
| 困难 | 13 | 5 | 18 | 3 | 54 |
| 压轴 | 3 | 3 | 6 | 5 | 30 |

- 每题所有必要行为通过才得分。允许不同修法。
- 原始百分制为题目得分 ÷ 127 × 100。回归扣分为失败项权重之和 ÷ 991 × 100。
- 原始分和扣分分别四舍五入到小数点后两位，再相减。最终分允许为负。

[阅卷题目目录](题目目录.md) · [题目来源和验证依据](题目来源与依据.md) · [第三方组件](NOTICE.md)

## 代码与复现

本仓库公开桌面程序、评分、场景和验证代码。固定宿主、参考插件、便携依赖及本地记录与源码分开。复现时先解压对应版本的完整包。以发行包的 `runtime`、`private/reference`、`private/deps` 和 `private/dom/node_modules` 补齐源码目录。使用同一标签下的源码并保留原换行。不要将私有测试或参考底稿放进作答目录。

| 路径 | 用途 |
|---|---|
| `interface/`、`desktop/` | 本地 MD3 界面与 Windows WebView2 窗口 |
| `app.py`、`options.py` | 流程编排、元数据、设置、并发推荐 |
| `prompt.py` | 统一生成界面显示与复制用的作答提示词 |
| `private/grade.py`、`private/assessment.py` | 快照、并行执行与汇总 |
| `private/case_*.py`、`private/browser.mjs` | 宿主流程、平台替身和实际页面操作 |
| `private/direct_manifest.json`、`private/guards/` | 题目与原有功能回归的登记 |
| `manifest.py`、`grading.py` | 版本、就绪、分数和报告一致性 |
| `report_upload.py` | 上传、重试和启动更新检查 |

开发复核在阅卷器目录运行。验证使用隔离临时副本，不上传测试记录。

```powershell
& .\runtime\python\python.exe -B -I -X utf8 -m pytest -p no:cacheprovider -q test_update_check.py private/test_scoring.py private/test_desktop.py
& .\runtime\python\python.exe -B -I -X utf8 private/verify_revision.py --exam '..\屎山基准v3'
```

重编桌面窗口使用 .NET Framework 4.8 和 Microsoft.Web.WebView2 1.0.4402.50，将 [NuGet 包](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.4402.50)的本地路径传给 `desktop/build.ps1 -Package`。编译或改动受保护文件后重新运行完整验证。`publish` 只创建本地就绪记录。
