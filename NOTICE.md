# 第三方内容与许可

LLMPK 阅卷器的原创代码采用仓库中的 MIT 许可证。以下组件沿用各自许可证，部分仅包含在发行附件中。

| 组件 | 用途与来源 | 许可文件 |
|---|---|---|
| [AstrBot 4.30.5](https://github.com/AstrBotDevs/AstrBot) | 试卷和便携阅卷器内的固定宿主源码，提交 `153d3f1` | 随附 `AstrBot/LICENSE`，AGPL-3.0 |
| [AstrNa 1.8.6](https://github.com/Sisyphbaous-DT-Project/astrbot_plugin_AstrNa) | 基于 `17719f1` 的评测用修改版本和对照版本，Windows 图标沿用原项目的 `logo.png` | 随附 `AstrNa/LICENSE`，MIT |
| [Lucide 0.468.0](https://lucide.dev/) | 本地界面图标 | `interface/LUCIDE-LICENSE.txt` |
| Microsoft.Web.WebView2 1.0.4402.50 | 便携包中的 Windows 窗口 SDK 与加载器 | `runtime/desktop/LICENSE.txt`、`runtime/desktop/NOTICE.txt` |
| Python 3.12.10、Node.js 24.16.0 | 便携版运行环境 | `runtime/python/LICENSE.txt`、`runtime/node/LICENSE` |
| Python 与 Node 第三方依赖 | 宿主、测试和 DOM 回放 | 各自的 `dist-info`、包内许可证和说明文件 |

试卷包括评测用插件和固定宿主源码。运行时使用系统提供的 WebView2 浏览器组件。站点配色、基础控件和动效与 LLMPK 共用。
