# 进展感知的重复调用提醒实验报告

## 研究问题

对多轮检索问答，比起 DeepSeek Harness 原有的连续相同参数提醒，基于结果的提醒能否减少重复交互？仅在规则筛出的可疑位置检查任务进展，能否进一步减少误提醒，同时维持答案质量并节约模型费用？实验分为原插件 A、结果规则 B、进展核验 C。方案和评测规模见[选题方案](进展感知重复调用提醒_选题方案.md)。

## 基线复现

使用 DeepSeek Harness 提交 `841f76d3c51966375ebed9b25512ebce4ac02079` 的原插件源码。文件的 SHA-256 为 `0407eaea2ebbbcf3c3af86b088fe31cba874261339f33968e3a91688666d8b32`。Node.js 24.9.0 直接执行原插件 `apply` 注册的 `tools/post-execute` 和 `agent/pre-step` 监听器。回放脚本传入固定配置、以简单对象替代消息构造和配置校验依赖。该实验观察原插件监听器的决策。 [固定提交源码](https://github.com/deepseek-ai/deepseek-harness/blob/841f76d3c51966375ebed9b25512ebce4ac02079/packages/guard/repeat-tool-reminder/src/index.ts)

| 固定输入轨迹 | 被跟踪调用数 | 原插件提醒位置 |
| --- | ---: | --- |
| 同一参数重复搜索 | 8 | 3、5、8 |
| 改写搜索词，返回相同文档片段 | 3 | 无 |
| 交替读 A、B，反复获取相同正文 | 6 | 无 |
| 同一轮里既有重复搜索，也有提供新事实的全文 | 4 | 无 |
| 相同搜索词，三次返回的内容有进展 | 3 | 3 |
| 依次找到导演、作品名和上映年份 | 3 | 无 |

改写搜索词与交替读文档都能绕过连续相同参数计数。在相同参数但内容变化的正例里，原插件仍发出提醒。最后三条轨迹用于验证设计边界，其中相同参数返回变化是人为构造的压力测试。六条轨迹均为合成输入，观察结果只适用于本次工程回放。

复现命令在仓库根目录运行。输出包含所有调用和提醒文本，保存于被 Git 忽略的 `artifacts/offline/upstream-replay.json`。

```sh
mkdir -p artifacts/upstream
curl -fL 'https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/841f76d3c51966375ebed9b25512ebce4ac02079/packages/guard/repeat-tool-reminder/src/index.ts' \
  -o artifacts/upstream/repeat-tool-reminder-841f76d3.ts
node scripts/reproduce-upstream.js
```

## 实验进度

基线复现完成。实现和评测结果将在同一报告按实际运行补充。
