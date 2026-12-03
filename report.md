# 进展感知的重复调用提醒实验报告

## 研究问题

对多轮检索问答，比起 DeepSeek Harness 原有的连续相同参数提醒，基于结果的提醒能否减少重复交互？仅在规则筛出的可疑位置检查任务进展，能否进一步减少误提醒，同时维持答案质量并节约模型费用？实验分为原插件 A、结果规则 B、进展核验 C。方案和评测规模见[选题方案](进展感知重复调用提醒_选题方案.md)。

## 基线复现

使用 DeepSeek Harness 提交 `841f76d3c51966375ebed9b25512ebce4ac02079` 的原插件。源码文件的 SHA-256 为 `0407eaea2ebbbcf3c3af86b088fe31cba874261339f33968e3a91688666d8b32`。首次回放由 Node.js 24.9.0 读取固定源码，以简单对象提供 schema 和消息构造接口。随后用 Node.js 24.22.3 和官方发布包 `@deepseek-ai/dsh-repeat-tool-reminder@0.2.3-alpha.3` 重跑，包内源码哈希一致，六条轨迹的提醒位置一致。回放直接执行原插件注册的 `tools/post-execute` 和 `agent/pre-step` 监听器，并传入固定配置。 [固定提交源码](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/guard/repeat-tool-reminder/src/index.ts)

| 固定输入轨迹 | 被跟踪调用数 | 原插件提醒位置 |
| --- | ---: | --- |
| 同一参数重复搜索 | 8 | 3、5、8 |
| 改写搜索词，返回相同文档片段 | 3 | 无 |
| 交替读 A、B，反复获取相同正文 | 6 | 无 |
| 同一轮里既有重复搜索，也有提供新事实的全文 | 4 | 无 |
| 相同搜索词，三次返回的内容有进展 | 3 | 3 |
| 依次找到导演、作品名和上映年份 | 3 | 无 |

改写搜索词与交替读文档都能绕过连续相同参数计数。在相同参数但内容变化的正例里，原插件仍发出提醒。最后三条轨迹用于验证设计边界，其中相同参数返回变化是人为构造的压力测试。六条轨迹均为合成输入，观察结果只适用于本次工程回放。

在仓库根目录运行 `npm ci --ignore-scripts` 和 `npm run reproduce:upstream`。输出包含所有调用和提醒文本，保存于被 Git 忽略的 `artifacts/offline/upstream-replay.json`。也可以直接回放源码，复验对应的哈希和钩子行为。

```sh
mkdir -p artifacts/upstream
curl -fL 'https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/841f76d3c51966375ebed9b25512ebce4ac02079/packages/guard/repeat-tool-reminder/src/index.ts' \
  -o artifacts/upstream/repeat-tool-reminder-841f76d3.ts
node scripts/reproduce-upstream.js artifacts/upstream/repeat-tool-reminder-841f76d3.ts artifacts/offline/upstream-source-replay.json
```

## A/B/C 工程回放

使用相同六条轨迹，将官方发布的 A 组监听器、B 组规则和 C 组核验流程并排运行。C 组由预设检查器返回相应的结构化结论，原文引句仍由检测器校验。表中数字为提醒送达所对应的被跟踪调用序号。

| 固定输入轨迹 | A 原插件 | B 结果规则 | C 进展核验 | C 核验结果 |
| --- | --- | --- | --- | --- |
| 同一参数重复搜索 | 3、5、8 | 3、7 | 3、7 | 停滞两次 |
| 改写搜索词，返回相同文档片段 | 无 | 3 | 3 | 停滞 |
| 交替读 A、B，反复获取相同正文 | 无 | 4 | 4 | 停滞 |
| 同一轮重复搜索并读到新增事实 | 无 | 4 | 无 | 有进展 |
| 相同搜索词三次返回变化内容 | 3 | 3 | 无 | 有进展 |
| 依次获得不同证据 | 无 | 无 | 无 | 未触发 |

换词搜索和 A/B 循环触发了结果规则。同一轮取得正文新事实时，B 发出通用提醒，C 采纳这批调用的预设进展结论后保持安静。`npm run replay:fixtures` 重放并保存全量记录到 `artifacts/offline/abc-replay.json`。给定调用序列与检查结论是工程测试输入。该回放尚无法估计语义模型的检出率、误提醒率、Agent 后续调用变化或费用。

### DSH 原生运行时联调

`npm run smoke:harness` 在官方 DSH `0.2.3-alpha.3` 的 Agent Loop 内运行三条代表轨迹，每条各跑 A、B、C，共 9 次。两路模型接口返回预设响应，原生工具注册、调用批次、提醒写入和评测日志由各自的真实实现处理。9 次均完整结束，只暴露 `search` 和 `get_document`，提醒次数与工程回放一致。C 在重复搜索、换词搜索和并行补充正文三个案例中分别写入 2、1、1 条检查用量事件。用量数值为模拟输入，用于核对日志链路。每次运行的返回内容、提醒和汇总保存在 `artifacts/offline/native-matrix-*/`。

在 Node.js 24.22.3 下从依赖锁重新安装后，24 项 Node 测试全部通过。Python 检索模块的隔离导入测试通过。付费批次启动前会向本地检索服务核对固定提交、索引版本和检索参数。

### 当前机制边界

B、C 使用最近 8 次调用。重复搜索候选要求至少 3 次相似结果，文档 ID 或内容指纹的 Jaccard 重叠至少为 0.75。重复正文比较文档与内容指纹，短循环可在 A/B/A/B 的第 4 次调用触发。每次提醒后跳过随后 3 次调用，每任务最多 3 条提醒。C 另限制为每任务最多 3 次核验，只有包含可核验引句、剩余问题与行动建议的 `stalled` 结果才能提醒。候选按整轮工具结果核验。

规则只把有可比较文档的结果纳入重复候选。原插件仍能提醒反复使用相同参数并收到空结果或错误的调用。核验器读取近期前缀和积累的证据记录，长正文及早期调用会有覆盖缺口。已截断内容会标记，缺少充分依据时由核验器给出 `uncertain`。

## BrowseComp-Plus 实验设计

### 题目划分

从官方实现提交 `046949032b0328319cc9a02663a759ec601d9402` 的证据 qrels 中提取 830 个唯一题目 ID。按 `SHA-256(固定种子 + ":" + 题目 ID)` 升序排列，固定前 6 题用于开发、接下来的 24 题用于正式实验，再留出 100 题作为人工片段标注素材池。已按官方文件重新计算一次，三个集合都与提交的 [split.json](evaluation/split.json) 一致，且互不相交。正式实验每题三组各跑两次，共 144 次。评分数据只供离线评分使用。 [官方证据 qrels](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/topics-qrels/qrel_evidence.txt)

片段实验计划使用上述素材池中的 40 个片段。两名成员依据观察位置以前的内容独立标注停滞、最早提醒位置和理由，之后复核分歧。停滞片段在最早合理位置至其后两次被跟踪调用内统计检出，正常片段统计误提醒。该指标包含第一层漏筛、冷却、额度限制和语义检查拒绝带来的后果。

### 观察指标

答对次数除以计划运行数，未完成任务计为失败，缺失运行单独披露。证据召回以实际返回给 Agent 的不同文档 ID 为分子，以官方标注证据数为分母。工具尝试分别统计 `search`、`get_document` 及合计。运行成本合计主模型和检查模型的实际 API usage，按固定峰时单价估算美元额，判分费用单列。DeepSeek 在不同时段的实付单价有差异，峰时折算用于三组比较。 [DeepSeek 模型与价格](https://api-docs.deepseek.com/quick_start/pricing/)

分析以相同题目和运行轮次配对。B 与 A 的比较观察结果规则增加的作用，C 与 B 的比较观察语义检查带来的增量。只有真实任务结果支持时，才判断调用和费用是否下降，以及答案质量能否维持。样本为 24 道题，统计时同一题的两次运行共享任务信息。

### 当前实测状态

已生成并校验 18 个开发运行位置及 144 个正式运行位置，正式组各占 48 个。北京时间 2026-12-03 15:18 使用本地配置的 DeepSeek API 做了单次连通性请求。HTTP 200，返回模型 `deepseek-flash`，API 报告 8 输入和 1 输出 Token。连通性原始记录保存在 `artifacts/live/deepseek-connectivity.json`。

本地已安装 Python 3.12.14 评测环境及经官方 SHA-256 校验的完整 Temurin 21.0.13.1。固定 Qwen tokenizer 从本地快照离线加载成功。已提取并核对 30 道开发和正式题、100 道回放候选题。文件仅有 `query_id` 和 `query`，两份输入的 SHA-256 分别为 `b6284f6d4a89697f2ad56ad339a9ca7eb5db774df91324e486ee15bfb84235b1` 和 `22ada16c799cb9958334fe5347aa0982082c2b6db2c96012efb8e48d61abb855`。命令和路径见[评测运行手册](evaluation/README.md)。

完整的固定 BM25 索引共 15 个文件、2,170,624,147 字节，逐文件按固定发布版本验证 Git 对象散列或 LFS SHA-256。实际检索探针返回 5 条结果，正文读取返回同一文档 ID，未知 ID 返回 `null`。随后让官方 DSH 运行 A、B、C 各一次，每次通过真实索引执行三次搜索和一次正文读取。A、B 各出现一条提醒，C 在预设检查结论为有进展时没有提醒。该联调仅模拟模型，检索与读取使用真实语料，无付费模型调用。索引清单、检索探针与原生联调摘要分别位于 `artifacts/benchmark/provenance/bm25-manifest.json`、`artifacts/benchmark/provenance/retriever-probe.json` 和 `artifacts/benchmark/preflight.json`。 [固定版本 BM25 索引](https://huggingface.co/datasets/Tevatron/browsecomp-plus-indexes/tree/100f8848487496770ad776df1af822690da79c3a/bm25)

BrowseComp-Plus 的真实模型运行数为 **0**，40 条人工复核片段也尚未收集和标注。答案正确率、证据召回率、检出率、误提醒率和任务运行费用尚无实测值。评测计划将模型批次安排在 DeepSeek 低价窗口。无论实付费率如何，组间成本指标都基于实际 API usage 统一折算，并与供应商账单分别记录。30 道题的标准答案已按题目 ID 核对，单独保存在 `artifacts/benchmark/scoring/`。答案评分阶段使用固定的官方 API 判分方案，需要独立的评分凭据。 [DeepSeek 官方费率](https://api-docs.deepseek.com/quick_start/pricing/) · [官方 API 判分方案](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/scripts_evaluation/evaluate_with_openai.py)

当前证据支持继续做真实开发题试跑。它复现了 A 的两个具体漏检，并验证了 C 可以在收到有原文依据的检查结论后，针对同一候选发出提示或保留正常检索。回答质量与净成本的研究假设仍待检验。
