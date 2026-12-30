# 本机多路检索与配对回归

智绘在同一个商品索引快照里并行使用不同的特征空间。原 CLIP ViT-B/32 的 512 维缓存继续提供原有的品类、零食分类、关联主图、设计质量与图文信号。新增的 SigLIP 2 Base 256 与 DINOv2 Small 分别使用 768 维和 384 维单位向量。DINOv2 使用整图及前景裁剪的 CLS 表征，尚未做逐部件框匹配。只比较同一模型的向量。

## 安装与启用

在项目根目录使用已有的虚拟环境，首次需要下载约 570 MB 公开权重。清单在 [multichannel_weights.py](../app/infrastructure/embedding/multichannel_weights.py)。通过 [SigLIP 2](https://huggingface.co/onnx-community/siglip2-base-patch16-256-ONNX)、[DINOv2](https://huggingface.co/onnx-community/dinov2-small) 与 [RapidOCR](https://www.modelscope.cn/models/RapidAI/RapidOCR) 的固定 ONNX 转换版本本地推理。安装脚本核对 SHA-256，服务进程无权重下载逻辑。无须额外安装 PyTorch 或 PaddlePaddle。

```sh
.venv/bin/python -m scripts.install_multichannel
.venv/bin/python -m scripts.build_multichannel --local
```

- 启用已有的 STUDIO_VECTOR_SEARCH 和 STUDIO_SEMANTIC_SEARCH 时，STUDIO_MULTICHANNEL 默认启用。设为 0 后切回原 CLIP 混合策略。修改代码或环境变量后，API 和所有 Worker 应在空闲时统一重新加载。
- 本机部署使用 runtime/models/multichannel 下的权重与数据目录下的 multichannel-v1.npz。多机需向各 Worker 提供相同版本的文件。未安装、缓存损坏、加载或编码失败时保留 CLIP。原有 CLIP 也不可用时沿用传统视觉检索。服务不会重写原向量或业务表。
- 缓存按预览图 SHA-256 对齐。增量不超过 64 张时，新图在加载快照时补算到内存。大批导入后重新运行上面的 build 命令，生成经校验的原子替换文件。超过 64 张未缓存图片时降级使用原 CLIP 直至重建。
- 包装 OCR 使用 PP-OCRv5 Mobile 检测与识别，最多处理 16 个以横排为主的区域。倾斜、竖排、曲面或花体字仍可能漏读。识别结果只作为品类提示和标题词项证据。断点仅保存查询向量与截短的词项摘要，不包含原始 OCR 文本和全库矩阵。

## 召回和排序

品类判断综合 CLIP 既有识别、三组近邻投票、SigLIP 2 中英文类别文本与包装用途词。用户明确指定的品类和强部件证据优先。主体和设计分别召回。保留原 CLIP 质量门槛，非零食的同类候选还可由 SigLIP 2 与 DINOv2 都支持的证据补充。零食保留原有子类及食品形态约束。严格检索遵守品类限制，普通推断只降权跨类候选。

[排序代码](../app/application/retrieval/fusion.py) 汇总各路的加权倒数排名，公式为 `sum(weight / (30 + rank))`，首位取 1。主体优先语义与结构，设计增加质量与场景意图通道，包装词和细分品类有匹配时单独计票。界面展示归一化融合分。它不表示概率，也不可直接和旧融合分比较。

## 离线回归

```sh
.venv/bin/python -m scripts.build_multichannel --eval
.venv/bin/python -m eval.multichannel clip
.venv/bin/python -m eval.multichannel rrf
.venv/bin/python -m eval.multichannel_report
```

需保留 P21 本机冻结图库、查询原图、两份运行清单、原 CLIP 及 Apple Vision 可执行文件。重复运行会更新 eval/runs/multichannel 下对应评估结果。用原始两套清单以及同一固定请求，通过 ProductTools 调用识别、主体检索、设计检索。使用隔离工作目录，禁用远程服务，不重新生成套图。校验图库和底图摘要、执行编码器、返回日志和去重规则。若增强方案回退则本轮失败，不计为多路成绩。

完整对比（本地文件 `eval/runs/multichannel/report.html`） 支持查看每款底图、两组 Top 5、跨类和缺位，以及按变化筛选。逐项数据（本地文件 `eval/runs/multichannel/cases.csv`） 和 汇总（本地文件 `eval/runs/multichannel/summary.json`） 保留原始计数。报告包含内部参考图，限本地分析。

品类准确率按完全匹配计算。Top 5 按每个查询固定五个位置的同类命中比例计算，缺失按未命中处理。来自同一商品、同标题别名、共享来源及近重复图都按原规则排除。42 款原盲测额外整组排除，历史上已使用过，后续需新留出集验证泛化。相同品类无法代替 SKU 相似性、商业审美或用户偏好标注。耗时为三个工具的实际计时中位数，含留出与去重，不含启动加载，受并行测试和系统负载影响。

## 本轮实测

本轮运行没有退回 CLIP，三种增强模型均在本机执行。固定的 142 款中，106 张底图被 PP-OCRv5 检出可用于检索的文字词项，其余图片仍可通过视觉特征检索。统计结果保存在[可复核基线](baselines/multichannel-142.json)。

| 样本 | 指标 | 原 CLIP 混合方案 | 多路 RRF |
| --- | --- | ---: | ---: |
| 100 款 | 识别正确 | 100/100 | 100/100 |
| 100 款 | 主体同类 | 499/500 | 500/500 |
| 100 款 | 设计同类 | 498/500 | 498/500 |
| 42 款 | 识别正确 | 39/42 | 40/42 |
| 42 款 | 主体同类 | 195/210 | 200/210 |
| 42 款 | 设计同类 | 193/210 | 197/210 |

- B036 随行杯（本地文件 `eval/runs/multichannel/preview.png`） 纠正了充电宝误判，主体和设计由 0/5 同时变为 5/5。P033 键盘的主体从 4/5 升为 5/5。
- B014 彩妆（本地文件 `eval/runs/multichannel/declines.png`） 的设计同类由 4/5 降为 3/5。眼影盘虽然被正确识别为彩妆，唇妆参考仍挤掉了一张同类图。P039 设计仍为 3/5。
- B015 随行杯与 B032 水瓶仍互相误判。原盲测中，主体候选集合有 34/42 款改变，设计集合有 37/42 款改变。两项同类率的净改善主要由一款商品贡献，尚不足以判断所有品类都受益。
