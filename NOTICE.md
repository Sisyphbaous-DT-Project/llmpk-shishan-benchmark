# 第三方内容与许可说明

本仓库（`llmpk-shishan-benchmark`）自己的代码采用 MIT 许可，见 `LICENSE`。
以下第三方内容**不适用** MIT，按其原许可证分发：

## AstrBot（题库素材，仅随 Release 资产生分发）

- 项目：AstrBot —— AI Agent Assistant
- 许可证：**GNU Affero General Public License v3.0（AGPL-3.0）**
- 用途：作为「被改坏的代码库」供模型修复，属于评测素材
- 分发方式：仓库内**不收录**，仅以未修改的源码形式放在 Release 的题库包里（`shishan-benchmark.zip`）
- AGPL-3.0 全文：https://www.gnu.org/licenses/agpl-3.0.txt
- 上游仓库：https://github.com/AstrBotDevs/AstrBot

由于 AGPL-3.0 要求分发时提供对应源码，题库包本身就是完整源码，未做二进制化处理。
如果你要二次分发或修改题库，请继续遵守 AGPL-3.0。

## AstrNa

- 作者：Sisyphbaous-DT-Project（本仓库同作者）
- 用途：与 AstrBot 一同作为评测素材，随题库包分发

## 其他

- `private/dom/` 下的 DOM 快照由测试流程抓取，仅用于本地用例断言
- 测试命名与判分规则（`grading.py`、`manifest.py`）为本项目原创，采用 MIT
