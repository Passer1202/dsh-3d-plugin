# 多轮检索中的上下文压缩与纠偏提醒

**DeepSeek Harness 官方插件与 `guided-v2` 的配对实验**　｜　智能软件工程课程项目

[中文实验报告](实验报告.md) · [下载 PDF](output/pdf/检索引导插件实验报告.pdf) · [120 题逐题结果](artifacts/benchmark/iteration-v20/paper/逐题结果.md) · [24 题消融](artifacts/benchmark/iteration-v21/README.md) · [公开复算](research/guided120/README.md)

## 120 题同题复测

在本地 BrowseComp-Plus 语料库上，两组都使用 DeepSeek-V4.1-Flash-1214、相同的原生 DSH 运行器和 100 轮上限。每题每组作答一次，官方组取此前封存的同题记录。按保守口径，`guided-v2` 的平均模型费用下降 **63.9%**，95% 区间为 58.0% 至 68.6%。答对数多 4 题，正确率差异没有达到统计显著。

| 指标 | 官方原版 | guided-v2 |
|---|---:|---:|
| 答对题数 | 61 / 120 | 65 / 120 |
| 正确率 | 50.83% | 54.17% |
| 平均每题费用（元） | 0.14708 至 0.14859 | 0.05314 |
| 每答对一题的成本（元） | 0.2893 至 0.2923 | 0.0981 |
| 平均决策轮数 | 19.28 | 17.92 |
| 第 95 百分位耗时（秒） | 69.36 | 55.22 |

![官方原版与 guided-v2 的题目配对及费用](artifacts/benchmark/iteration-v20/paper/comparison.svg)

官方组有一次网关中断，费用区间反映缺失回执可能产生的成本。新版设计参考过这些题目的早期表现，两组分批运行。该结果适用于这批题，无法证明新题上的准确率不下降。

[冻结配置与题号](artifacts/benchmark/iteration-v20/plan.json) · [精确费用和轮次 CSV](artifacts/benchmark/iteration-v20/paper/pairs.csv) · [统计与区间](artifacts/benchmark/iteration-v20/paper/summary.json) · [逐题费用图](artifacts/benchmark/iteration-v20/paper/costs.svg) · [累计答对数](artifacts/benchmark/iteration-v20/paper/rounds.svg)

## 24 题开发消融

只在 `guided-v2` 内开关常规纠偏提醒。两组各自从空会话开始，独立跑满 24 题，均答对 **17/24**。开启组平均每题 0.05157 元，关闭组 0.07043 元。平均节省 26.8%，95% 区间为 −2.4% 至 45.5%。节费集中在少数长会话，单独启用提醒的费用优势尚未达到统计显著。该批结果与 120 题分开报告。

[消融明细](artifacts/benchmark/iteration-v21/逐题结果.md) · [消融统计](artifacts/benchmark/iteration-v21/summary.json) · [用量核对](artifacts/benchmark/iteration-v21/closure.json)

## 插件和运行方式

[原生插件](src/dsh-plugin.js)在工具返回时压缩重复片段、保留文档编号和再次读取的入口。在下一轮开始前，它检查新文档比例、是否只搜不读和反复出现的假设，提出可检验的下一步。规则只用题干和本次会话中已有的工具记录，不读取参考答案或相关性标注。

使用[运行器](src/runner.js)时，官方组设为 `mode: 'A'`。本分支的实验配置为 `mode: 'C'` 和 `detectorOptions: { flashProfile: 'guided-v2' }`，论文中的 G 表示这一插件配置。实测源码固定在 [22bc680](https://github.com/Passer1202/dsh-3d-plugin/tree/22bc680b32e8f9a1eeddc0fd7386831cae48c989)。

在仓库根目录执行以下命令，只用公开统计文件复算表格和图形，无需模型密钥或本地索引。

```sh
python3 -B research/guided120/paper_tables.py
python3 -B research/guided120/paper_figures.py
python3 -B -m unittest discover -s research/guided120
```

## 历史材料

[本分支的 32 题前期记录](docs/guided-v2/README.md) · [早期开发记录](前期实验报告.md) · [旧版 120 题报告](https://github.com/Passer1202/dsh-3d-plugin/blob/5d22e836fc57c7acb7825d7b0daa48364c6b72f3/实验报告.md) · [完整实验索引](experiment-status.md) · [选题方案](进展感知重复调用提醒_选题方案.md)

## 工程验证

使用 Node.js 24.22.3。命令在仓库根目录运行。

```sh
npm ci --ignore-scripts
npm test
node --test research/guided120/ablation.test.mjs
node scripts/demo-guided-v2.js
npm run reproduce:upstream
npm run replay:fixtures
npm run smoke:harness
```

回放使用固定合成轨迹，检查原插件提醒位置、结果规则以及检查结果对提醒的影响。输出记录位于 `artifacts/offline/`。官方 DSH 依赖由 `package-lock.json` 固定为 `0.2.3-alpha.3`，原提醒插件的源码另校验到选题使用的上游提交。 [DeepSeek Harness 固定提交](https://github.com/deepseek-ai/deepseek-harness/tree/841f76d3c51966375ebed9b25512ebce4ac02079)

`smoke:harness` 使用官方 DSH Agent Loop，用预设 API 响应驱动检索、提醒和日志链路，无需密钥。

## BrowseComp-Plus

开发与正式评测使用同一份完整 BM25 索引和固定工具配置。查询文本提供给 Agent，答案及证据标签在离线评分阶段读取。将真实模型密钥配置为环境变量 `DEEPSEEK_API_KEY`，也可填入仓库根目录下被 Git 忽略的 `.env` 并使用 `node --env-file=.env` 启动。运行日志、标注和下载数据放在 `artifacts/`。 [评测运行手册](evaluation/README.md) · [BrowseComp-Plus 论文](https://aclanthology.org/2026.acl-long.1023/)
