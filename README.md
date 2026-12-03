# 进展感知的重复调用提醒

课程项目以 DeepSeek Harness 的重复调用提醒为基线，研究多轮检索问答中何时该提醒 Agent 调整检索方向。A 组加载官方原插件，B 组根据返回内容和近期调用识别重复，C 组按相同规则筛查，再核验任务相关信息是否增加。任务使用 `search` 和 `get_document` 两个原生只读工具。 [选题方案](进展感知重复调用提醒_选题方案.md) · [实验报告](report.md)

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
