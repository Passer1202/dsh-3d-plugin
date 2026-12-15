# 复现官方插件与 guided-v2 的配对实验

[实验报告](../../实验报告.md) · [PDF](../../output/pdf/检索引导插件实验报告.pdf) · [120 题结果](../../artifacts/benchmark/iteration-v20/paper/逐题结果.md) · [24 题消融](../../artifacts/benchmark/iteration-v21/README.md)

## 复算论文图表

以下命令从已提交的匿名统计重建两个独立的比较。主表只有官方原版和 `guided-v2`。消融表只有该插件内部的常规提醒关闭组和开启组。默认运行逐项核对存档，不调用模型或改写文件。

```sh
python3 -B research/guided120/paper_tables.py
python3 -B research/guided120/paper_figures.py
python3 -B -m unittest discover -s research/guided120
```

在保留完整 Git 历史的仓库可额外执行 `python3 -B research/guided120/paper_tables.py --git`。使用 Node.js 24.22.3 且已安装锁定依赖时，执行 `node --test tests/*.test.js research/guided120/ablation.test.mjs` 检查插件和消融消息隔离。

## 同题复测的历史记录

这组脚本只测 [`22bc680`](https://github.com/Passer1202/dsh-3d-plugin/tree/22bc680b32e8f9a1eeddc0fd7386831cae48c989) 上的 `guided-v2` 默认配置，沿用 [120 题的顺序](../../artifacts/benchmark/iteration-v18/study.json#L48-L169)。旧组沿用 [`5d22e83`](https://github.com/Passer1202/dsh-3d-plugin/tree/5d22e836fc57c7acb7825d7b0daa48364c6b72f3) 的封存结果。新插件的设计参考过这批题的旧表现，不能把复测称为新的独立确认。

### 包含早期组别的附加核对

在本次评测分支的仓库根目录执行以下命令。只需 Python 3，无需密钥、数据集或模型调用。

```sh
python3 -B research/guided120/analyze.py
python3 -B research/guided120/behavior.py
python3 -B research/guided120/post_review.py
python3 -B research/guided120/figures.py
python3 -B -m unittest discover -s research/guided120
```

第一条核对题号、模型版本、费用上下界、匿名评审覆盖率和配对统计。具备完整 Git 历史时可加 `--git`，额外核对提交中的原始文件。行为分析计算同一份原始工具返回值在插件处理前后的 UTF-8 字节数，每次工具返回只计一次。它不能直接换算成模型 token 或费用。相关性分析在判分后才使用该题的文档标注，公开材料只给出数量。完整轨迹、原始回执、匿名映射和评分材料保存在本机，公开复算不能代替重新评阅或供应商对账。

### 如何隔离作答、核账与评分

1. [冻结与执行](run.mjs)从旧配置取原始题号，逐次核对插件源文件与 [协议](../../artifacts/benchmark/iteration-v20/plan.json) 中的摘要。新组在本批的 `runs` 目录内沿用 DSH 原生试验条件 C，报告统一标记为 G。没有将历史回答或搜索轨迹放进该进程的请求。首题结束后以三路并发运行。仅对瞬时传输故障原样重发一次，明确的限流拒绝按客户端退避规则处理。
2. [逐轮重放](reproduce.mjs)只在运行停止且 120 个位置全部交卷或耗尽题内预算后启动。它使用相同 BM25 服务和当时的模型响应，重新执行原生插件并核对每个请求正文的哈希。重放前后比较文件快照。所有模型请求都由本地响应替代。
3. [费用核验](audit_run.py)核对发送见证、响应编号、费用回执、重发、用量和运行轨迹。按[官方空闲时段计价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)，每百万 token 的未缓存输入、缓存输入、输出分别为 1 元、0.02 元、4 元。网关丢失回执只在同一请求原样重发成功后按区间计入，上界取相同输入全部未命中缓存并用满 4,096 个输出 token。
4. [匿名评审](review.py)在完成核验后才打开已封存的参考答案。每名评审拿到不同编号和顺序的独立材料。全量双评，分歧项单独交给第三名新评审。题内耗尽且没有有效答案计错。没有把旧评审分数提供给新评审。
5. [统计](analyze.py)按题配对。正确率差用双侧精确 McNemar 检验，费用差和节费率用按整题有放回抽样的 95% 百分位区间，20,000 次，种子 124003。保守情形使用 G 的费用上界与对照的下界。另一端反向取值。计费不确定性与抽样不确定性分开报告。延迟的第 95 百分位取排序后第 114 个值。
6. [工具行为](behavior.py)和[文档相关性](post_review.py)用于解释机制。相关文档召回率先对每题计算命中标注文档数占比，再对 120 题取平均。读取正文要求实际调用 `get_document` 且返回相应文档。读到相关文档不保证模型用对证据。

旧组与新组分批作答。不同批次的网络、缓存和服务负载可能影响时延和费用。一次同题结果不会自动替换默认版本。

## 24 题开发消融

[原计划](../../artifacts/benchmark/iteration-v21/plan.json)沿用原开发集顺序。G 与 M 在独立目录中对每题分别创建一次同版本 DSH 会话。两组都用原生条件 C。M 在模型请求发出前，按完整消息内容和顺序移除由 `progress-repeat-reminder` 产生的消息，保留输入问题、工具消息、拒答保护和最后作答指令。不能直接以关闭全部引导的开关替代这种处理。

初始费用上限触发时已有 25 份完整答卷。按继续完成 24 对的要求，评分前将[续跑清单](../../artifacts/benchmark/iteration-v21/continuation.json)封存。第 13 题关闭组已完成的 31 次决策在自己的会话内按同一请求摘要恢复。全部其他题由原会话交卷或独立启动。两组独立抽样，原有已交卷会话的剩余轮数不能转移到别题。[可用轮数与实际支出核对](../../artifacts/benchmark/iteration-v21/README.md)。

[执行](ablation.mjs) · [接续](finish_ablation.mjs) · [离线重放](replay_ablation.mjs) · [核账与盲评](close_ablation.py) · [统计表](paper_tables.py) · [图表](paper_figures.py)

## 导出纸质报告

根目录的 `实验报告.md` 是正文源文件。已安装 Chrome、Playwright、marked 和带 pypdf 的 Python 时，执行 `node research/flash1214/print_report.cjs`。必要时用 `PDF_PYTHON` 选择 Python 解释器。脚本离线排版，检查每页是否溢出，校正中文文字映射，再写入 `output/pdf/检索引导插件实验报告.pdf`。
