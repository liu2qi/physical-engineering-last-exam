# 提交说明（截止 2027-01-05 23:59 UTC = 北京时间 2027-01-06 07:59）

竞赛页：https://www.kaggle.com/competitions/physical-engineerings-last-exam
官方 kit：google-research/ple（2026-12-17 已克隆核对，commit 5cf736f）

## 当前状态（2026-12-17）
- 已完成：原创 harness（serve.py/harness.py）、submission.yaml（官方 kit
  spec 解析器校验通过）、README、WRITEUP 草稿（960 词）、三张图（架构图
  为真图；score/cost 与失败分解为明确标注的模板图，待真实数据重生成）、
  13 个单元测试全过、合成验证全过（synthetic/results.json，明确标注非
  真实分数）、.gitignore/.gitattributes、Apache-2.0 LICENSE。
- 本轮关键修复：旧版给 Claude Opus 5.5 发 `temperature`，官方
  docs/models.md 明确该模型对此返回 HTTP 400，且无效模型请求算 harness
  失败——旧版正式评测会全军覆没。已改为不发采样参数、流式调用、
  cache_control 缓存标记、429/5xx 退避重试、400 按字段自适应降级、
  cancel 快速收尾、上下文压缩、append 分块写入。
- 未完成：GitHub 公开仓（见下卡点）、官方 kit check 全流程（需 Docker）、
  29 个开发任务真实 artifacts、跨模型对照数据、Kaggle Writeup 提交。

## 零预算方案（已定，不花 API 钱）
- Stage 2 正式评测模型：`google-cloud/claude-opus-5-5`（11 个赞助模型
  之一，已逐字核对）。Google 提供评测 key、费用全免；自带 key 与外部
  模型服务器被出口代理拦截。推理强度在 submission.yaml 设为 `high`
  （网关默认 `max`）控成本、冲性能-成本帕累托前沿；删该行即恢复 max，
  冻结前可改。换模型只需改 submission.yaml 一行，harness 与模型无关。
- 本地生成 artifacts（$0）：竞赛页明确允许用自托管开源模型或个人 API
  生成 artifacts、在 Writeup 写明、再把 model_api 切回赞助模型，不要求
  付费 judge（主办方会重打分）。定为 gpt-oss:20b + Ollama（官方
  docs/local-models.md 实测路线），同一服务器兼任本地 judge。代价：
  20B 本地模型分数远低于 Opus 5.5，dev 数字只能当下限、Writeup 须明说。
  注意 kit 的 docs/rules.md 公平竞赛条款写 artifacts 应来自声明模型，
  与竞赛页说法有张力；竞赛页为准且全程记录来源，提交前建议在论坛确认。
- 本机（Muse VM）跑不了 dev 集：无 Docker、无 GPU、内存 7.8GB 且近满；
  官方要求 Docker + uv + Harbor，单任务容器 2-4 CPU/4-12GB，另加
  serve 栈 2 CPU/4.25GB，完整 dev 集单槽需 6 CPU/16.25GB；dev 数据集在
  Hugging Face 门控（需本人账号接受条款 + HF_TOKEN）。
- 不用免费档商业 API（需本人注册拿 key，配额/限速扛不住 29 个长任务）。
- 最低成本付费备选（未购买、需批准才启用）：自有 GCP 项目跑
  kit/model_proxy，用便宜赞助模型（gemini-3.8-flash 或 gemma-4-26b）
  生成 artifacts + judge，先跑子集测单任务成本再决定是否跑满 29 个。

## GitHub 仓库卡点（2026-12-17）
- 用户已同意建公开仓，仓库名定为 `physical-engineering-last-exam`，
  GitHub 账号 liu2qi 已连接。
- Muse 尝试创建该公开仓被 GitHub 拒绝：403 Resource not accessible by
  integration，疑为 Muse GitHub App 未安装或未选择仓库。不要重复尝试。
- 待用户完成 GitHub App 仓库选择（或手动建空仓
  physical-engineering-last-exam）后，Muse 再推送本目录内容并记录
  40 位 commit SHA。仓库内容已备齐，可直接建仓推送。

## 需要刘双齐本人确认/做的事
1. GitHub App 仓库选择或手动建仓（上条）；完成后告知，Muse 推送。
2. 确认 Stage 2 模型 claude-opus-5-5 + 推理强度 high（或改 max/换模型）。
3. 确认零预算 artifacts 路线（本地 gpt-oss:20b）；若有可用 GPU 机器或
   愿意批准最低成本付费备选，告知。HF 门控数据集需本人接受条款。
4. 冻结后亲自在 Kaggle 填 Writeup（Project Links 放仓库链接、顶部放
   40 位 commit SHA）、点 Submit 并截图。内部目标北京时间 2027-01-04 晚。

## 冻结前逐项核对
- [x] submission.yaml 的 model_api 与官方 11 模型清单逐字一致
- [x] 模型端点环境变量名与 kit 注入一致（MODEL_BASE_URL/MODEL_API_KEY/
      MODEL_NAME，OPENAI_* 镜像）
- [ ] kit check 全流程通过（需 Docker 机器）；artifacts/ 为官方 runner
      真实产物（≤512 MiB、≤10000 文件、无 LFS/符号链接、未手改）
- [ ] WRITEUP ≤2000 词（现 960 词），三张图数字全部来自真实运行记录
      （figures/make_figures.py 重生成，模板图不得提交）
- [ ] 仓库无密钥/个人信息；LICENSE 为 Apache-2.0；仓库公开（或私有期
      安装 ple-submission GitHub App、赛后公开）
- [ ] 官方 Rules 复核：中国大陆参赛与领奖资格、组队与 Writeup 份数

## 红线
硬编码答案、针对特定任务绕过检测、手改 artifacts 刷分 = 取消资格。
合成验证结果与模板图不得写进 Writeup 当真实分数。正式提交前先给用户
看、等确认。
