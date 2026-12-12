# BrowseComp-Plus 评测

用同一份固定语料和同一个 Native DSH Agent 运行三种提醒方式。A 使用原版，B 用结果规则提醒，C 先筛查再核验进展。首轮正式实验中 B 和 C 的筛查规则相同。当前 C 使用更宽松的重叠阈值，并检查连续回访旧资料的情况。版本、BM25 参数、文本截断、模型、预算和费率见 [config.json](config.json)。[split.json](split.json) 只保存题目 ID。从固定提交的官方证据 qrels 提取 830 个唯一 ID，按带固定种子的 SHA-256 排序，先取 6 道开发题，再取 24 道正式题，随后 100 道作为独立片段来源池。首轮正式实验每组每题两次，共 144 次。每题的组顺序轮换，每次创建独立 Agent 和会话。

## 环境和数据

需要项目指定的 Node.js、Python 3.11 或 3.12，以及包含 `jdk.incubator.vector` 模块的完整 Java 21。把依赖、官方仓库和生成结果放在忽略目录。 [Pyserini 1.2.0](https://pypi.org/project/pyserini/1.2.0/)

```sh
npm ci --ignore-scripts
python3.11 -m venv artifacts/benchmark/venv
source artifacts/benchmark/venv/bin/activate
python -m pip install -r evaluation/requirements.txt

git clone https://github.com/texttron/BrowseComp-Plus.git artifacts/benchmark/upstream
git -C artifacts/benchmark/upstream checkout --detach 046949032b0328319cc9a02663a759ec601d9402

export HF_HOME="${PWD}/artifacts/benchmark/huggingface"
python evaluation/prepare.py --upstream artifacts/benchmark/upstream --verify-split-only
python evaluation/prepare.py --upstream artifacts/benchmark/upstream --output artifacts/benchmark/questions.jsonl

hf download Tevatron/browsecomp-plus-indexes --repo-type dataset \
  --revision 100f8848487496770ad776df1af822690da79c3a --include 'bm25/*'
hf download Qwen/Qwen3-0.6B --revision c1899de289a04d12100db370d81485cdf75e47ca \
  --include config.json tokenizer.json tokenizer_config.json vocab.json merges.txt special_tokens_map.json
```

macOS arm64 使用 Python 3.12 时，可以给 `pip install` 增加 `-c evaluation/constraints-macos-arm64.txt`，复用本次验证环境的传递依赖版本。可设 `HF_TOKEN` 处理访问限制。问题准备脚本对数据表只投影题目和 ID，并解码选中行。索引下载约 2.17 GB。将下载命令打印的快照路径加上 `/bm25` 交给检索服务，在另一终端运行后续命令。

```sh
export JAVA_HOME="${PWD}/artifacts/benchmark/jdk/jdk-21.0.13.1+2/Contents/Home"
export PATH="${JAVA_HOME}/bin:${PATH}"
python evaluation/retriever.py --upstream artifacts/benchmark/upstream --index \
  artifacts/benchmark/huggingface/hub/datasets--Tevatron--browsecomp-plus-indexes/snapshots/100f8848487496770ad776df1af822690da79c3a/bm25
```

上面的 `JAVA_HOME` 指向本机验证过的 Temurin。其他机器使用其完整 Java 21 安装路径。

官方预建索引提供完整固定语料。检索服务使用固定版本的上游 `BM25Searcher`，每次最多返回 5 条、每片段 512 tokenizer tokens，正文上限 8,192 tokenizer tokens。向 Agent 返回实际正文及截断标记。两个 Native 工具参数分别为 `search(query)` 和 `get_document(doc_id)`。数据来源和用法见[上游 README](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/README.md)。

## 运行与评分

采样使用环境变量 `DEEPSEEK_API_KEY`。若通过本地忽略的 `.env` 提供凭据，可用 `node --env-file=.env evaluation/run.mjs …`。原方案的 GPT‑4.1 API 判分另需 `OPENAI_API_KEY`，当前采用下节的 Codex 盲评。DeepSeek 的公开模型名是服务端别名，正式开跑前核对它对应配置中的版本，并保留各 API 返回的模型标识与 usage。开发集用于验证预算和参数，正式实验各组共享冻结配置。 [DeepSeek 模型和费率](https://api-docs.deepseek.com/quick_start/pricing/)

开发阶段可以在本地 `.env.openai` 填写 `OPENAI_API_KEY`，使用 `gpt-6-luna` 运行 DSH Agent 和 C 组核验器。该文件由 Git 忽略。OpenAI 开发日志应使用单独的输出目录，费率按 OpenAI 的标准价格估算。`--use-env-proxy` 读取已有代理配置，使用代理时请在 `NO_PROXY` 中保留 `127.0.0.1` 以便访问本地 BM25。[GPT-6 Luna 模型说明](https://developers.openai.com/api/docs/models/gpt-6-luna)

```sh
node --use-env-proxy --env-file=.env.openai evaluation/run.mjs --stage dev --provider openai \
  --questions artifacts/benchmark/questions.jsonl --output artifacts/benchmark/dev-openai-luna
```

安排付费批次时，优先选北京时间工作日 18:00 至次日 09:00 的低价窗口。工作日 12:00 至 14:00 也为低价，周末及中国法定节假日全天低价。当前 `deepseek-flash` 的低价输入缓存未命中、缓存命中和输出分别为每百万 Token 0.15、0.003 和 0.60 美元。先跑开发题，再按实际 usage 估计正式批次总开销。 [DeepSeek 官方费率](https://api-docs.deepseek.com/quick_start/pricing/)

```sh
node evaluation/run.mjs --check-retrieval
node evaluation/run.mjs --stage formal --plan
node --env-file=.env evaluation/run.mjs --stage dev --questions artifacts/benchmark/questions.jsonl --output artifacts/benchmark/dev
node --env-file=.env evaluation/run.mjs --stage formal --questions artifacts/benchmark/questions.jsonl --output artifacts/benchmark/formal

python evaluation/judge.py --upstream artifacts/benchmark/upstream \
  --runs artifacts/benchmark/formal --answers artifacts/benchmark/scoring/answers.jsonl \
  --output artifacts/benchmark/judgments.jsonl

node evaluation/metrics.mjs --runs artifacts/benchmark/formal \
  --qrels artifacts/benchmark/upstream/topics-qrels/qrel_evidence.txt \
  --judgments artifacts/benchmark/judgments.jsonl --output artifacts/benchmark/summary.json
```

`--check-retrieval` 只检查本地服务的启动状态、固定版本和检索参数。启动批次及运行每道题前都会执行同一项检查。发生本地 BM25 传输故障时，当前运行保存已有记录，批次随即停止。

每次运行保留工具参数、可见返回、提醒、实际 usage、最终答案与 DSH 会话事件。运行目录已有记录时，追加 `--resume`，冻结配置和题目散列须与原记录相同。恢复保留已完成的记录和中断的原始轨迹，把已启动而缺少最终结果的运行计为中断，然后继续未启动的任务。同一目录由一个运行进程使用。

评分进程单独读取标准答案，复用官方 API 判分提示和解析函数，评委 usage 独立输出。省略 `--answers` 时，评分器从固定数据集版本读取标签。评分 API 失败和解析失败保留错误记录，统计时将已完成但判分缺失的答案保留为未知。评分器每次使用新输出文件，重复执行会重新调用评分 API。 [官方 API 判分](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/scripts_evaluation/evaluate_with_openai.py)

当前每题最多 100 轮主 Agent 决策，最后生成答案的一轮计入轮数，独立核验请求的费用仍计入总成本。Luna 开发批次各组统一使用 15 分钟单题超时，以容纳长轨迹和临时限流等待。每条运行记录保存 `steps`，判分后 `stepsToCorrectAnswer` 显示答对所用的轮数。每组的 `correctAnswerSteps` 列出每个答对的运行和轮数。旧记录缺少轮数时会尝试从会话事件恢复。配对轮次只比较两组都答对且均有轮数的题。

C 最多核验 3 次，相邻核验至少间隔 12 个主 Agent 决策轮。核验器可选择程序提供的引文编号，并提出最多两个针对不同证据缺口的查询。程序依据逐条核对的线索和有限的关键词构造查询，用同一 BM25 试查，并向 Agent 展示与同一缺口有关的片段。候选可以是新资料，也可以是此前只读过摘要的资料。每次试查按 `source: pivot` 写入工具轨迹，计入搜索次数。`candidateDocIds` 保存返回过的候选，`result` 只包含发给 Agent 的片段。汇总的 `pivotSearches` 和 `averagePivotSearches` 可单独查看试查开销，证据召回按 Agent 可见文档计算。

Luna 的主 Agent 继续使用支持 Chat Completions 工具调用的 `none` 推理强度，单独的 C 核验请求使用 `low`。C 运行到最后一轮时，插件提示提交有依据的答复，并在该次请求中关闭新工具调用，日志写入 `budget_notice`。[GPT‑6 Luna 模型说明](https://developers.openai.com/api/docs/models/gpt-6-luna)

C 提交无法确定的草稿且此前已有检索结果时，允许一次复核，最多占用总预算内的 6 个剩余决策轮。此时插件把注意力拉回被问到的事实，要求重新查不同候选或来源，或在存在直接支持时给出带限定的结论。该干预单独记录为 `draft_review`。

当前 C 在第 94 个决策轮整理草稿，记录为 `draft_checkpoint`。至少 8 轮后准备提交答案时，C 可以使用一次 `answer_audit` 核对引用的材料和候选结论。复核使用题目、草稿和可见的检索材料。收到有来源支持的修订建议时，可以试查一条替代查询，实际提供的材料计入召回，模型请求计入费用。开局计划可通过 `initialPlan` 配置开启并单独记录为 `planning`。

统计按各组的正式调度计数。中断、超时和预算耗尽进入分母。证据召回按实际返回的唯一证据 ID，曲线用最后一次可见覆盖率延伸至组内最长调用序列。使用实际 API usage 按统一峰时费率估算成本，输入区分缓存命中和未命中。缺失 usage 的费用保留未知，评分费用和供应商账单独立记录。

`pairedComparisons` 按同题同轮计算组间差值，先在每道题内平均两轮，再在题目间平均。每个指标只对两组均有完整配对数据的题目计算，输出题数和配对运行数。区间对题目进行 10,000 次固定种子的重采样，取双侧 95% 百分位区间。

### 独立同题确认

`confirmation.py` 的 `freeze` 根据固定种子生成互不重叠的开发题和确认题，`questions` 从固定数据版本提取题号和题干。用 `run-pairs.mjs --protocol`、`--cohort`、`--questions` 和 `--output` 开跑，`--plan` 可以先检查冻结清单。续跑使用 `--resume`，有效尝试会复用，失败尝试与轨迹仍保存。每道题交替安排原版与新版的先后。开发集支持 `--max-pairs` 小范围检查，确认集始终使用完整清单。

Luna 的 `--concurrency 1` 至 `4` 控制同批并行题数，默认 1。主模型和核验器共用同一进程的请求及 token 额度，按服务端响应头调整间隔。使用同一配额时，分批顺序启动，每次只让一个会话负责采样。跨进程没有共享额度，重启会丢失冷却状态。长题的排队时间计入每题 15 分钟，多个长上下文同时接近 100 轮时，先降低并发再续跑。用 `requests.jsonl` 检查 429、排队时长和实际并发，费用同时报告有效运行与全部尝试。

当前开发版合并了两层 HTTP 重试，单个逻辑请求含首次发送至多四次。额度允许时，短请求可在等待 token 的大请求前发出。每个排队请求最多被越过两次，累计估算量不超过其自身的四分之一且不超过 16,384 token。限流冷却、请求间隔和安全余量始终生效。进展核验在排队中超时会标记为 `checker-queue-timeout`，保留次数和检查间隔。已经发送但缺少 usage 的情况继续按费用未知处理。

采样完成后，`confirmation.py answers` 读取本地评分用的参考答案，`confirmation.py blind` 生成匿名评分材料。揭盲后先运行 `metrics.mjs`，再用 `confirmation.py assess` 核对配对调度、正确率与费用。只有确认集两项预设门槛全部通过才记为联合胜出。开发集单独汇总。Luna 新清单包含缓存写入和长上下文费率，旧清单可按其原有价格重算。[当前冻结协议](../artifacts/benchmark/iteration-v9/protocol.json)

### 在 DeepSeek Flash 上做配对测试

对新题测试提前核验版时，在 `confirmation.py freeze` 后加 `--provider deepseek --flash-profile split-fast`，生成计划和采样时分别在 `run-pairs.mjs` 后指定 `--provider deepseek` 和相同的 `--flash-stop-cny` 金额。此配置的复查由本地规则触发，主模型负责核验和作答。各阶段合计最多 100 轮。新题从头运行。复用官方记录的历史批次在启动时还会核对同目录的 `plan.json` 和每条官方记录的摘要，避免误启动重跑。[开发批次与接入方式](../artifacts/benchmark/iteration-v14/README.md)

创建新协议时在 `confirmation.py freeze` 中显式指定 `--provider deepseek`。采样时 `run-pairs.mjs` 也需传同一选项，使用 `DEEPSEEK_API_KEY`。两组受测模型和 C 组核验器都用 Flash，关闭思考模式。协议固定模型、费率、100 轮、900 秒和题目，两组的检索均使用本地 BM25。不要从 Luna 复制基线答卷。工作日高峰与空闲时段费用不同，同题比较按统一美元峰值价，实际预算另以人民币估算。[官方计价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

Flash 运行器支持 1–16 道题并行，一个任务内按轮请求。建议先用 4，检查检索延迟、HTTP 429/503、超时和缓存命中率，稳定后再测 8 和 16。该上限为项目设置。[服务端按账号限制并发](https://api-docs.deepseek.com/zh-cn/quick_start/rate_limit/)。可传 `--flash-stop-cny 7.5`，已知费用达到阈值后停止发起新请求。在途请求仍可能产生费用，跨时段和法定节假日费率以账单为准。续跑沿用原始阈值并累计历史请求。余额不足或请求费用无法确认时先核对记录。

### 恢复本地检索故障

源批次停止后，可根据已记录的 BM25 传输错误准备新的输出目录。恢复脚本按同题同轮重跑 A/B/C 整个区块，保留无关记录，原目录继续作为故障和费用的核算依据。恢复后，评分和统计读取新目录。模型正常报错与达到用量预算的运行仍按原方案计入结果。

```sh
node evaluation/recover_retrieval.mjs --source artifacts/benchmark/formal \
  --destination artifacts/benchmark/formal-verified --plan-output artifacts/benchmark/formal-recovery-plan.json
node --env-file=.env evaluation/run.mjs --stage formal --questions artifacts/benchmark/questions.jsonl \
  --output artifacts/benchmark/formal-verified --resume
```

### Codex 盲评

项目的 [Codex 配置](../.codex/config.toml) 默认使用 GPT‑6.3 Astra，独立代码审查由 [reviewer](../.codex/agents/reviewer.toml) 负责。离线判分单独选择 [blind_judge](../.codex/agents/blind_judge.toml)，使用 GPT‑6.2 Sol ultra。模型分工只影响 Codex 会话，受测模型由实验协议指定。[Codex 子智能体配置说明](https://developers.openai.com/codex/subagents/)

在 36 题开发对照中，使用 [score.py](../artifacts/benchmark/iteration-v12/score.py) 的 `prepare` 生成两份独立材料。每名评分员在全新会话中只读自己的 `reviews/review-N/input.jsonl`，只写同目录的 `votes.jsonl`。每行仅含原样的 `id` 和布尔值 `correct`。每份材料按独立编号重新排序，编号绑定匿名原始 ID、题干、参考答案、待评答复和评分员角色。交换文件、修改材料、缺项、重复或混入其他批次会报错。`assess` 遇到分歧会生成 `reviews/adjudicated/input.jsonl`，交给第三个全新会话，待其提交后再次执行。评分材料与映射分目录，独立会话遵守读写范围，仍共享宿主机文件权限。汇总保存所请求的模型、档位和文件哈希，这些信息本身无法证明服务端实际使用的模型。

以下命令用于早期三组实验的单份裁决导入。

采样结束后，将可判答复分配给 Codex 盲评。相同题目的答复放在同一份评阅材料中。评阅员只接触指定的 `shard-XX.jsonl`，依据官方参考答案比对规则逐条记录 `{id,correct}`。每个 `correct` 都为 JSON 布尔值，可附简短理由和信心等级。`private-map.json` 单独用于结果揭盲。抽查和分歧复核在揭盲前完成。 [官方评分规则](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/search_agent/prompts.py)

```sh
python evaluation/blind_judge.py prepare --runs artifacts/benchmark/formal-verified \
  --answers artifacts/benchmark/scoring/answers.jsonl --output artifacts/benchmark/formal-verified-blind --shards 3
python evaluation/blind_judge.py reveal --packet artifacts/benchmark/formal-verified-blind \
  --verdicts artifacts/benchmark/formal-verified-blind/adjudicated.jsonl \
  --output artifacts/benchmark/formal-codex-judgments.jsonl
node evaluation/metrics.mjs --runs artifacts/benchmark/formal-verified \
  --qrels artifacts/benchmark/upstream/topics-qrels/qrel_evidence.txt \
  --judgments artifacts/benchmark/formal-codex-judgments.jsonl --output artifacts/benchmark/formal-summary.json
```

## 人工前缀回放

从回放来源池抽取任务后，保留 A 组或官方公开轨迹按步切出的前缀。下面生成回放池的纯题目输入，再以 A 组采集 ID 为 `549` 的源轨迹。可重复传入 `--query-id` 采集其他池内任务。示例步数须是已生成轨迹的有效边界。

前缀评估优先使用 Native DSH 的 A 组记录。官方公开 BM25 轨迹保留成功调用的参数和文本，但归档把模型输出展平，缺少可核验的并行批次边界及部分失败内容。官方轨迹可补充选例，进入精确前缀评估需要可核验的步边界。 [官方归档](https://huggingface.co/datasets/Tevatron/browsecomp-plus-runs/tree/3c2b136c6382d2f7d43587bbc0a77f68b024c339/bm25) · [官方轨迹写入逻辑](https://github.com/texttron/BrowseComp-Plus/blob/046949032b0328319cc9a02663a759ec601d9402/search_agent/openai_client.py#L231-L349)

```sh
python evaluation/prepare.py --upstream artifacts/benchmark/upstream --replay-pool \
  --output artifacts/benchmark/replay-questions.jsonl
node --env-file=.env evaluation/run.mjs --stage replay --query-id 549 \
  --questions artifacts/benchmark/replay-questions.jsonl --output artifacts/benchmark/replay-source
node evaluation/replay.mjs --extract-run artifacts/benchmark/replay-source/repeat-1/A/549.json \
  --trace artifacts/benchmark/replay-source/traces/549-A-1.jsonl \
  --through-step 6 --output artifacts/benchmark/fragment.jsonl
```

每行记录 `id`、`queryId`、`question`、`batches`、`annotations` 和 `consensus`。每批保留模型发起调用的顺序，每个调用含 `tool`、`arguments`、`documents` 和 `error`。两位标注者分别填写 `{annotator, stalled, earliestCall, rationale}`，复核填写 `consensus` 的 `stalled`、`earliestCall`、`rationale`。正常片段的 `earliestCall` 为 `null`。标注时逐步只查看截至当前批次的信息，停滞片段至少再保留两次被跟踪调用评估延迟。

```sh
node --env-file=.env evaluation/replay.mjs --fragments artifacts/benchmark/annotated.jsonl --output artifacts/benchmark/replay.json
```

回放要求 20 个停滞和 20 个正常片段，从问题和首个调用开始为 A、B、C 重建状态。输出停滞时间窗命中、正常误提醒、提前提醒和逐条内容，可人工核对提醒的依据与调整建议是否有效。时间窗命中只统计发出位置，正式的有效提醒率需要复核提醒内容。
