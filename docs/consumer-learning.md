# P6 持续采集、独立审稿与文案偏好

在作品中展开「查看选图依据 → 商品事实与消费评价」，带有「公开页提取」的记录来自自动采集。展开卖点文案可以核对候选、审稿状态和文案反馈的影响。普通用户上传底图即可，只有确认同款时才建议额外填写完整标识，例如「本品SKU=clinique:2153395」。

## 商品资料如何刷新

[订阅清单](../configs/product_feeds.json)按 SKU、品类、地址绑定公开商品页。当前 15 页包含 9 个 Ulta 页面和 6 个 Target 页面，例如 [Ulta 唇妆](https://www.ulta.com/p/always-on-longwear-matte-liquid-lipstick-xlsImpprod14411007?sku=2306278)与 [Target 水瓶](https://www.target.com/p/-/A-95106159)。采集器只读取订阅页随页面公开返回的内容。站点可见的评价往往只有一部分，未核验购买状态、评价者身份和激励关系。

- [采集器](../scripts/collect_evidence.py)核对 HTTPS 地址和商品标识，从 Product 结构化数据、Target 对应 TCIN 的商品描述提取可识别的属性。只接受具体评价，排除评分汇总和其他商品的评价。新增来源须先核对页面中的商品 ID 和品类，按现有清单格式登记。新站点需要增加提取器和测试。
- [资料定义](../app/application/retrieval/feed.py)只保留出处、时间、规格和详情标签、评价正文指纹、主题、星级倾向。同一 SKU 按采集顺序最多保留 100 条不同评价。统计时再跨 SKU 按指纹去重。英文主题词典没有覆盖的评价只参与盘点。未保存页面正文、用户名或评价原文。
- [首批快照](../knowledge/product_feed.json)可离线使用。刷新结果写入 `knowledge/product_live.json`，按 SKU 合并，单页异常时保留上次成功记录。临时文件写入后先同步到磁盘，再原子替换，锁文件为 `.cache/product_feed.lock`。清单移除的来源不再参与召回。
- [检索](../app/application/retrieval/product_knowledge.py)同时读取 P5 人工资料、可选导入目录、首批和滚动快照。文件变化后下次查询更新缓存。相似商品评价只能提示消费者关心什么。涉及本款性能或规格的声明仍须核对本款依据，按 [P5 的流程](product-knowledge.md)整理。此路径不修改 MySQL、向量库或会话库结构。

在项目根目录运行下列命令之一。默认间隔 24 小时，允许 6 到 168 小时。未到期的来源跳过。持续模式遇到失败时一小时后重查，正常来源仍按原周期刷新。

```bash
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B -m scripts.collect_evidence
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B -m scripts.collect_evidence --watch --hours 24
```

也可在智绘自己的 `.env` 中设置 `STUDIO_PRODUCT_SYNC=1`。下次通过 `python -m app.launch` 启动时，由带 API 的启动器托管采集进程。只运行 Worker 或直接启动 Uvicorn 不会启动采集。两种启动方式择一。多机器部署须让读取快照的节点拿到同一份更新文件，文件锁只管理同一目录内的并发。

## 从商品线索到上图文案

1. [文案策划](../app/application/design/marketing.py)整理本款可见特征、已确认卖点和购买顾虑。配置视觉连接后，在线模式可用 `STUDIO_COPY_VISION=1` 开启视觉写稿，按 [ad_copy v6](../configs/prompts.toml)发送最长边 512 像素的主体缩略图和受控线索。用户指定的文案、禁写要求和包装原话优先。
2. 设置 `STUDIO_COPY_JUDGE=1` 可另外调用所选对话模型评审。两种模型名称须不同。启用这些模型可能产生费用。关闭独立评审时保留本地规则评审。采集与独立评审默认关闭，均不需要在前端输入密钥。
3. [卖点工具](../app/application/tools/selling_copy.py)先检查本款证据、重复及违禁声明，随后将通过的候选去重并匿名编号。[独立评审](../app/application/evaluation/copy_panel.py)按 ad_judge v1 判断是否有依据，并对辨识度、购买理由、自然度各打 0 到 3 分。审稿只接收线索、顾虑与候选文字，无法看到原图、评价原文、来源身份和先验分数。否决的稿件移除。超预算、漏号或格式异常时舍弃新增视觉稿，沿用规则评审。调用由 Harness 记录。
4. 在「设计与文案反馈」选择「喜欢这类文案」或「少用这类文案」。一套作品保留最近一次反馈，可在设计记忆中撤销。下次按当前用户、品牌和品类调整合格候选的排序，缺品类时需匹配相同主体。每票影响 2 分，总影响限制在正负 3 分。明确要求文风时不使用偏好重排。反馈不会修改已有成图、模型权重或其他用户的排序。

## 同批 42 款回归

[精简基线](../eval/baselines/p6-consumer.json)记录了各款文字、图片指纹、分数和单列的真实模型验证。完整报告在本机 `eval/runs/p6-consumer/`。打开 `summary.html` 看更改，打开 `report.html` 查看全部套图、盲选并导出选择。保留同级图片目录和 P5 成品目录。

| 指标 | P5 | P6 |
| --- | ---: | ---: |
| 卖点图内部审美均分（5 分制） | 3.7344 | 3.7410 |
| 三张广告图内部均分（不含白底） | 3.7278 | 3.7300 |
| 来源检查通过 | 168/168 | 168/168 |
| 具有依据的 19 款中覆盖关注词的数量 | 18 | 18 |

首批快照有 14 组规格标签、14 组详情标签和 42 条按正文指纹去重的公开评价，其中 15 条提取到可用主题。8 款召回了自动采集的评价。召回不保证最终改稿。42 款中 5 款改了卖点图，27 款保留原稿，10 款继续不叠加卖点文字。场景、白底和细节图逐张指纹相同。内部评分有 4 款上升、37 款持平、1 款下降。B031 保留自带 USB-C 充电线的信息，卖点图得分从 3.2196 降至 2.9572，三张广告图的平均分下降 0.08747。没有真人投票或销售转化数据，不能据此推断销量提升。

离线回归不发送图片，不调用外部模型。重放依赖原冻结集、P5 成品、素材及本地模型，使用空的新目录名。重放会隔离滚动快照，以首批快照为准。

```bash
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B -m eval.marketing p6-replay --workers 3
PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B -m eval.creative_report p6-replay --base p5-evidence
```

真实模型与偏好实验单列。保留原始本机结果时，运行 `PYTHON_DOTENV_DISABLED=1 .venv/bin/python -B -m eval.consumer_report p6-consumer` 只读取现有日志并重建摘要。

- 在耳机、充电宝、唇妆上各用一次智谱 GLM-4.6V-Flash 写稿、一次 DeepSeek Flash 审稿。6 次调用成功，共 4,826 token，按项目价格表估算 0.002619 元，以账单为准。3 款视觉新稿均未通过筛选，独立评审评的是本地合格候选。此轮没有调用生图。随后调整了「试色」「自带线」等有依据短语的误拦截规则，仅通过离线回归与模拟响应验证，实际采用率有待新一轮授权测试。
- 模拟偏好实验给原首选文风减 2 分，32 款有备选的商品里 20 款改选。此数只说明排序对反馈敏感。用户隔离、品牌隔离、覆盖和撤销另由 [专项测试](../tests/test_consumer.py)验证。
