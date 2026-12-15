# `guided-v2` 原生 DSH 插件改进说明与本地验证记录

> 本目录记录 `antigravity/guided-v2-experiment` 分支相对 `main`（`contrast`）的代码改动、本地 32 题对照验证结果、评测与盲评方法、参考文献以及组员在 120 题测试集上的一键接入方式。  
> **兼容性承诺**：本分支**完全未改动** `main` 中的 `contrast` 档位、`src/lean-retrieval.js` 原有逻辑、`src/hypotheses.js`、`src/unread.js` 及 `artifacts/benchmark/iteration-v18` 历史数据，原有 172 项单元测试与 `demo-contrast.js` 行为 100% 保持不变。

[本地 32 题逐题结果](逐题结果.md) · [原始精度 CSV](pairs-32.csv) · [离线三组演示脚本](../../scripts/demo-guided-v2.js) · [新增单元测试](../../tests/guided-v2.test.js)

---

## 一、相对 `contrast` 解决了什么问题

在 `iteration-v18` 120 题结果中，`contrast` 已实现 **-56.4%** 节费，但逐题诊断暴露了 4 个可改进点：

1. **输出 Token 话痨膨胀与 P95 延迟飙升**：`contrast` 的 6 段 987 字符提醒在工具轮次诱发长篇独白，平均输出 Token 较原版 `A` 增长 **+34.1%**（8 题达到 303~750 tok/step，其中 6 题答错），P95 延迟由 69.4s 升至 93.9s。
2. **定长压缩误切关键事实**：“打开黄金文档仍答错”从 `A` 的 6 题增至 `contrast` 的 10 题（如 `Q245` 在 0 提醒、4/4 黄金文档均打开下 `contrast` 仍负于 `A`）。
3. **提醒时机偏早与词面审计过粗**：177 次提醒中 173 次由 `search-without-read` 触发（仅 4 次 `low-novelty`），127 次触发时尚无未读黄金文档；且假设词提取仅到单词粒度（如将 `"New York"` 拆为 `["new","york"]`）。
4. **压缩耦合在自定义适配器层**：`contrast` 依赖 `ChatCompletionsAdapter.projectMessages`，无法作为独立原生 DSH 插件挂载到任意标准 `LlmAdapter` 上。

---

## 二、`guided-v2` 核心架构与文件清单

本分支仅修改 3 个已有文件、新增 6 个源码/测试/演示文件（全部遵循 DeepSeek Harness 原生生命周期规范，运行时**仅调用单个 `deepseek-flash` 模型、关闭思考模式、0 额外核验模型费用**）：

| 文件 | 改动说明 |
|---|---|
| [src/passage-extract.js](../../src/passage-extract.js) | **高保真分句与事实保真提取**：`smartBoundary` 按段落/句子边界对齐避免腰斩日期与数量；`factualDensityScore` 对有词面锚定的窗口给予年份/单位/专名实体加权；合并命中同一文档的全部历史查询词；`extractOmittedSections` 在首次截断长正文时附带过滤网页样板（`References`/`External Links`/`Navigation` 等）后的 `omitted_sections` 章节目录。 |
| [src/adapters.js](../../src/adapters.js) | **前缀稳定 `tools/post-execute` 适配器 + 通用 Coding Agent 适配器**：`createRetrievalAdapter` 首轮搜索原文保留、第 2~10 轮保留 Rank-0 摘要保护多跳桥接实体、10 轮后切换 `expanded` 提取控费，长正文首次压缩+二次可逆全量+三次 `same_body`；另内置 `createCodingAdapter`（行号感知 `read_file` 去重、`grep` 文件追踪、`bash` 头尾压缩与错误循环检测），支持独立开源场景。 |
| [src/guided-v2.js](../../src/guided-v2.js) | **外科手术式停滞检测与简洁提醒**：优先识别真实低新颖度停滞（`novelty <= 20%` 连续 2 轮），将 `search-without-read` 门槛抬高至 `4 轮/8 次` 与 `8 轮/16 次` 避免打断前几轮正常探索；保留 1 个高置信跨查询（`>=2` 独立查询 + `>=3` 额外线索）未读槽位与第 28 轮后期收敛提醒；升级多词短语假设审计（`["new york"]`）；全分支保留候选实体联想引导；明确约束工具轮回复 `<=1 short sentence` 以根治话痨输出。 |
| [src/dsh-plugin.js](../../src/dsh-plugin.js) | **原生独立 DSH 插件 `progress-retrieval-guard`**：同时挂载 `tools/post-execute`（前缀稳定压缩，无需魔改 `ChatCompletionsAdapter`）、`agent/pre-step`（停滞引导）与 `agent/turn-stopping`（零检索核验保护 + `step <= 16` 早退拒答拦截）。暴露 `compress`、`enableGuidance`、`enableRefusalGuard`、`enableCodingAdapter` 开关，方便后续直接做 2×2 消融实验。 |
| [src/lean-retrieval.js](../../src/lean-retrieval.js) / [src/runner.js](../../src/runner.js) / [evaluation/confirmation.py](../../evaluation/confirmation.py) | 注册 `'guided-v2'` 档位；`runner.js` 在 `flashProfile === 'guided-v2'` 时以恒等 `projectMessages` 挂载原生插件，并通过 `onRawObservation` 保留未压缩原始文档 ID 用于精确召回率统计。 |
| [tests/guided-v2.test.js](../../tests/guided-v2.test.js) / [scripts/demo-guided-v2.js](../../scripts/demo-guided-v2.js) | 8 项单元测试（覆盖前缀字节级稳定、可逆重读、早退拦截、2×2 开关、独立 Coding Agent 插件）及零成本三组离线对比演示。 |

---

## 三、本地评测方法与防泄露说明（与 120 题协议对齐）

- **模型与指纹**：`deepseek-flash`（`thinking: { type: "disabled" }`），实测服务端 `system_fingerprint` 为 `73542ed2c8053d571c85d712aa4ac397`，与 `artifacts/benchmark/iteration-v18/study.json` 中的 `DeepSeek-V4.1-Flash-1214` 一致。
- **固定检索服务**：`texttron/BrowseComp-Plus` 固定提交 `046949032b0328319cc9a02663a759ec601d9402`，预建 BM25 索引 `100f8848487496770ad776df1af822690da79c3a`（`k=5, k1=0.9, b=0.4`，摘要 512 tokens / 正文 8,192 tokens，`Qwen/Qwen3-0.6B` 分词器）。
- **费用口径**：按 [evaluation/flash-transport.mjs](../../evaluation/flash-transport.mjs) 的官方公式，基于每次 API 返回的 `usage`（`prompt_tokens`、`completion_tokens`、`prompt_cache_hit_tokens`）逐请求累加，统一折算为闲时人民币单题费用：
  `((input - cached) * 1.0 + cached * 0.02 + output * 4.0) / 1_000_000` 元。
- **匿名盲评**：`Val-16` 全部 48 份答卷经随机打乱并赋予 16 位匿名哈希 ID 隐藏组别后，按 BrowseComp-Plus 官方评分准则逐条独立判分再揭盲；`Dev-16` 采用官方 `GRADER_TEMPLATE` 匿名盲评并人工复核全部差异题。
- **零数据泄露**：本地 32 题全部取自 `iteration-v16/protocol-study.json` 的 `retrieval` 池（剔除 `iteration-v18` 已用的 24 道开发题），**与 120 题确认集及 160 题预留测试池 0 重叠**。仓库仅公开题号与数值指标，不提交任何题干、参考答案或答卷原文。
  - `Dev-16`（开发调参 16 题）：`249, 653, 1220, 875, 751, 672, 81, 775, 236, 551, 785, 610, 1257, 1259, 1096, 605`
  - `Val-16`（未参与调参的留出验收 16 题）：`380, 688, 3, 1153, 1060, 1243, 632, 731, 1046, 287, 885, 396, 1036, 867, 1152, 571`

---

## 四、本地 32 题三组对照验收结果

> 注：`n=16` / `n=32` 属于小样本开发与留出验收（`n=32` 时单题占 3.1 pp，正确率差的标准误约 ±9.7 pp），用于验证稳定性、节费、去话痨与延迟改善；正式大样本正确率检验请以组员 120 题测试集为准。

### 1. 样本外留出验收集 `Val-16`（`n=16`，最终版匿名盲评）

| 组别 | 盲评正确率 | 折算闲时单题费（元） | 平均轮数（中位） | 搜索 / 精读 | 平均输出 Token（单轮峰值） | 证据召回 / 打开黄金题 | 中位 / P95 耗时 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 官方 `A` | 8/16 (50.0%)* | 0.1723 | 20.6 (20.5) | 40.7 / 2.5 | 2,682 (171) | 47.7% / 11 | 27.8s / 88.3s |
| `contrast` | 12/16 (75.0%)* | 0.0464 | 16.3 (13.0) | 30.8 / 3.7 | 2,577 (320) | 61.9% / 13 | 23.8s / 57.8s |
| **`guided-v2`** | **10/16 (62.5%)*** | **0.0408** | **14.8 (12.5)** | **23.8 / 3.1** | **1,900 (169)** | **54.0% / 12** | **14.2s / 83.5s** |

*\*注：`Q688` 参考答案存在人名拼写笔误，三组均准确答出该球员的真实全名；若按严格字面判错则三组同步减 1（`A` 7/16、`contrast` 11/16、`guided-v2` 9/16），`guided-v2` 仍领先 `A` +12.5 pp。*

### 2. 合并 32 题汇总（`Dev-16 + 最终 Val-16`，`n=32`）

| 组别 | 盲评正确率 | 折算闲时单题费（元） | 相对 `A` / `contrast` 节费 | 平均轮数 | 搜索次数 | 平均输出 Token（单轮峰值） | 缓存命中率 | 中位 / P95 耗时 |
|---|---:|---:|:---:|---:|---:|---:|---:|---:|
| 官方 `A` | 19/32 (59.4%) | 0.1448 | — | 18.0 | 35.2 | 2,615 (436) | 82.3% | 27.5s / 50.1s |
| `contrast` | 19/32 (59.4%) | 0.0540 | -62.7% / — | 17.7 | 32.9 | 3,052 (535) | 85.4% | 23.4s / 80.0s |
| **`guided-v2`** | **19/32 (59.4%)** | **0.0460** | **-68.2% / -14.8%** | **16.0** | **26.5** | **2,132 (286)** | **84.4%** | **18.5s / 62.8s** |

### 3. 探索性负向消融结论（实验代码已从分支清理，供汇报参考）
我们在同一 32 题上额外验证了“同模型非思考版 Flash 约束自核验 + 拒答后 Pass 2 干净上下文回溯”（原实验代号 `guided-v3`）：
- **Pass 2 拒答回溯**：11 道拒答题救回率 `0/11`，却使单题费用增加 `+64%`（`0.0483 → 0.0790 元`），与 `iteration-v17` 结论一致；
- **同模型弱核验**：32 题中出现假阳性误判（将 `Q1259` 原本 3 轮答对的答案打回改错），印证 *Asymmetric Verification* (`arXiv:2510.06135`) 中核验器需强于生成器的前提。因此本分支收敛为干净的单轨 `guided-v2`。

---

## 五、组员复现与 120 题测试指引

### 1. 零费用本地验证（不需要 API Key 或 BM25 索引）
```sh
git fetch origin
git checkout antigravity/guided-v2-experiment
node --test tests/*.test.js
node scripts/demo-guided-v2.js
node scripts/demo-contrast.js
node scripts/smoke-harness.js
```

### 2. 在 120 题或新预留测试池上运行 `guided-v2`
`evaluation/confirmation.py` 与 `src/runner.js` 已原生支持 `guided-v2` 档位：
```sh
# 1. 冻结新协议（示例：使用 --flash-profile guided-v2）
python3 evaluation/confirmation.py freeze \
  --provider deepseek --flash-profile guided-v2 \
  --development-count 24 --confirmation-count 120 \
  --output artifacts/benchmark/guided-v2-test/protocol.json

# 2. 若需在 runHarnessTask 中直接调用，传入：
#    mode: 'C', detectorOptions: { flashProfile: 'guided-v2', finalizeAtLimit: true }

# 3. 后续做 2x2 机制消融时，无需改代码，直接组合 detectorOptions 布尔开关即可：
#    - 仅压缩（关提醒）：{ flashProfile: 'guided-v2', compress: true,  enableGuidance: false }
#    - 仅提醒（关压缩）：{ flashProfile: 'guided-v2', compress: false, enableGuidance: true  }
#    - 完整版（默认）：  { flashProfile: 'guided-v2', compress: true,  enableGuidance: true  }
```

---

## 六、主要参考资料

1. **BrowseComp-Plus** (ACL 2026): https://aclanthology.org/2026.acl-long.1023/ · https://arxiv.org/abs/2508.06600
2. **AgentDiet: Trajectory Reduction for LLM Coding Agents** (FSE 2026): https://arxiv.org/abs/2509.23586
3. **DTOC: Directory-guided Truncation and On-demand Context** (2026): https://arxiv.org/abs/2609.26121
4. **Cognitive Bias Signatures in Search-Equipped LLM Agents** (AWS, 2026): https://arxiv.org/abs/2611.05720
5. **Pushing Test-Time Scaling Limits of Deep Search with Asymmetric Verification** (Zeng et al., 2025): https://arxiv.org/abs/2510.06135
6. **RedundancyBench** (`arXiv:2605.29893`) · **Progress Mirage** (`arXiv:2607.25152`) · **Semantic Early-Stopping** (`arXiv:2606.27009`)
7. **Anthropic Context Engineering for AI Agents** (2025): https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents
8. **DeepSeek 官方计价文档**：https://api-docs.deepseek.com/zh-cn/quick_start/pricing/
