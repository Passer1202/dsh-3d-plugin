# 固定费用下的长文重复阅读实验

## 预先确定的比较

从固定的 830 道题中排除 260 道历史题或预留题，从剩余 570 道按预先指定的种子取 12 道，再加入原 24 道，共 36 道开发题。三组均使用原来的 GPT‑6 Luna、固定 BM25 索引、单次最多五条摘要和 100 轮主模型决策上限。评估口径以全部 36 题为主，另报新增 12 题和原 24 题。按题统计正确率、答对轮次、完整模型费用和工具用量。[冻结协议](protocol.json) · [抽样与题干凭据](question-provenance.json)

官方组使用 DeepSeek Harness 原版提醒。现用组保留已有的检索转向、证据压缩和答前核验。候选只改变同一题再次打开被截断长文时返回的段落。第一次读取沿用原来的开头，后续读取使用题干和此前已返回的搜索词给文内窗口打分。原文只略超长度上限时仍返回开头。按固定分词器核算，单次正文至多 8,192 token，整个工具响应也不能比原前缀更长。主模型仍可能收到比重复标记更多的内容，因此最终按 API 实际用量核算。[选段实现](../../../evaluation/retriever.py) · [主模型工具入口](../../../src/search-tools.js)

在新 12 题上，分别采样官方、现用和候选三组。旧 24 题沿用核实过的官方和现用组历史数据，候选从头独立作答。总计 108 个比较位置，其中 60 个新运行。保存所有失败尝试，按协议修复基础设施错误，用尽预算计错。全批作答结束后读取标准答案，隐去分组进行两次独立评阅。采用候选需要同时满足在 36 题上比现用组至少多答对一题，且每题平均费用不增加。这个门槛用于开发筛选，重复使用的开发题存在选择偏差。[复用校验](retain.py)

## 运行版本与盲评隔离

采样使用提交 `7245ca6` 中的 17 个冻结文件。运行期间独立开发的短请求调度和重试改动不计入本次效果。若当前分支已继续开发，可在仓库根目录把采样源还原到本地忽略目录，再用 Node 24.22.3 对照原计划。以下命令只读出 Git 文件、核对计划，不会启动付费采样。需要已经准备好题干文件。

```sh
base=artifacts/benchmark/iteration-v12
mkdir -p "$base/frozen-src"
git archive 7245ca61fa54e69141626e1ed6c0cc1c9ec76c3d src package-lock.json \
  evaluation/config.json evaluation/split.json evaluation/retriever.py \
  evaluation/run.mjs evaluation/run-pairs.mjs evaluation/openai-pacer.mjs \
  | tar -x -C "$base/frozen-src"
node "$base/frozen-src/evaluation/run-pairs.mjs" --cohort development \
  --protocol "$base/protocol.json" --questions "$base/development-questions.jsonl" \
  --plan | cmp - "$base/current-plan.json"
node "$base/frozen-src/evaluation/run-pairs.mjs" --cohort development \
  --protocol "$base/protocol.json" --questions "$base/development-questions.jsonl" \
  --plan --focus-repeated-document | cmp - "$base/focused-plan.json"
```

[核对配对记录](grade-labels.py) 通过后才读取参考答案。执行 `score.py prepare` 单独生成两份随机重排的答卷，两名 GPT‑6.2 Sol ultra 分别在新会话中评分。每份文件的匿名编号绑定本批答复及评阅角色，无法用第二份评分文件直接覆盖第一份。执行 `score.py assess` 核对全部编号及判断，分歧项单独交给第三个新会话。运行时使用 GPT‑6 Luna 的核验器只见模型草稿及检索证据。[盲评流程](../../../evaluation/README.md#codex-盲评)

## 本轮状态

新增的 12 题已在 Luna 上完成官方组和现用组的 24 次运行。1,094 个 HTTP 请求均返回 200。官方组两道长题在等待额度期间达到 900 秒时限，分别完成了 89 次和 95 次模型决策。降低并发后，两题均正常用尽 100 轮。按冻结费率，两个未完成尝试可观察的费用合计 0.30229 美元，包含在 1.44402 美元的采样费用下界内。每次超时各有一条未报告用量的事件。原计划的长文候选暂停，未读取新增题参考答案，尚无三组正确率结论。[采样汇总](luna-sampling.json)

转向部署模型的小批量对照使用较早的 12 道固定开发题，和本轮新增题无交集。[Flash 对照协议](flash/protocol.json)
