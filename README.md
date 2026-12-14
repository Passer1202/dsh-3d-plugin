# 进展感知的重复调用提醒

**Flash 1214 实验，2026 年 12 月 14 日**　新版短测中，官方插件和本文完整版均答对 5/8 题，本文模型费低 32.5%，费用区间跨过零。另有 100 题离线检索诊断。正式留出题尚未开始作答。[实验设计与预算](research/flash1214/README.md) · [短测与逐题结果](artifacts/benchmark/iteration-v16/README.md) · [公开数据复算](research/flash1214/verify.py)

## 前期结果

课程项目以 DeepSeek Harness 的重复调用提醒为基线，研究多轮检索问答中何时该提醒 Agent 调整检索方向。任务使用 `search` 和 `get_document` 两个原生只读工具。在 GPT‑6 Luna 的 24 道配对开发题上，官方插件答对 12 题，本文插件答对 15 题，平均每题模型费用降低 69.8%。[选题实验报告](实验报告.md) · [选题方案](进展感知重复调用提醒_选题方案.md)

**DeepSeek Flash 新题验证**　将 `split-fast` [冻结在 53bfdf7](https://github.com/Passer1202/dsh-3d-plugin/tree/flash-split-fast-20261212) 后，另抽 12 道没参与过开发的题，两组从头作答。官方答对 **6/12**，冻结版答对 **8/12**，每题模型费由 0.09162 元降至 0.05129 元，**节省 44.0%**。冻结版在 11 题上更便宜，但平均每题多用 6.6 秒。正确率差异未达到统计显著，默认配置不变。[新题逐题结果与费用](artifacts/benchmark/iteration-v15/README.md) · [离线复算](artifacts/benchmark/iteration-v15/verify.py)

**DeepSeek Flash 开发测试**　用于筛选方案的另 12 题上，官方插件答对 9 题，提前核验版答对 11 题。平均每题模型费用由 0.07075 元降到 0.03406 元，节省 51.9%。本地工具调用从 221 次增至 431 次。新版有一道题受益于对长文重新选段。仅使用原版文档开头的事后对照为 10/12，节省 48.6%。开发结果与新题验证分开报告。[开发题实验记录](artifacts/benchmark/iteration-v14/README.md) · [核账脚本](artifacts/benchmark/iteration-v14/verify.py)

默认配置确认停滞后会锁定一个证据缺口，最多试查两个候选查询，并把与该缺口相关的新片段连同待查文档交给 Agent。试查没有合适结果时，提示 Agent 换线索或来源验证同一个事实。[检索转向验证](report.md#停滞后的检索转向)

插件也会在提交前核对候选答案和引用证据，必要时直接试查替代来源，给 Agent 留出复查轮次。[逐题轮次与费用](artifacts/benchmark/iteration-v10/analysis.json) · [实验记录](report.md)

## 工程验证

使用 Node.js 24.22.3。命令在仓库根目录运行。

```sh
npm ci --ignore-scripts
npm test
npm run reproduce:upstream
npm run replay:fixtures
npm run smoke:harness
```

回放使用固定合成轨迹，检查原插件提醒位置、结果规则以及检查结果对提醒的影响。输出记录位于 `artifacts/offline/`。官方 DSH 依赖由 `package-lock.json` 固定为 `0.2.3-alpha.3`，原提醒插件的源码另校验到选题使用的上游提交。 [DeepSeek Harness 固定提交](https://github.com/deepseek-ai/deepseek-harness/tree/841f76d3c51966375ebed9b25512ebce4ac02079)

`smoke:harness` 使用官方 DSH Agent Loop，用预设 API 响应驱动检索、提醒和日志链路，无需密钥。

## BrowseComp-Plus

开发与正式评测使用同一份完整 BM25 索引和固定工具配置。查询文本提供给 Agent，答案及证据标签在离线评分阶段读取。将真实模型密钥配置为环境变量 `DEEPSEEK_API_KEY`，也可填入仓库根目录下被 Git 忽略的 `.env` 并使用 `node --env-file=.env` 启动。运行日志、标注和下载数据放在 `artifacts/`。 [评测运行手册](evaluation/README.md) · [BrowseComp-Plus 论文](https://aclanthology.org/2026.acl-long.1023/)
