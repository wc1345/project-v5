# 对照：检索层 vs agent

同一批题跑两遍。**只摆事实，不判对错**——判分得人来。

| | 检索层 `ask_v2` | agent `agent_v2` |
|---|---|---|
| 怎么查 | 规则按问法选关系，一跳 | 模型看结果再决定下一步，最多 4 步 |
| 走不走模型 | 不走 | 走（每步一次调用） |
| 出什么 | 边 + 原文 | 一句话 + 引用原文 |
| 花钱 | 0 | 每步几分钱 |

## A1　SAM 3 能做哪几类分割和跟踪任务？

**检索层**（认出：SAM 3，6 条边）

```
SAM 3（Model）
→ SUPPORTS 单目标分割
    SAM 3 maintains full backward compatibility with SAM 2's visual prompting for single-object segmentation
→ SUPPORTS 可提示分割
    Pick a specialized family only when you need promptable segmentation (SAM 3)
→ SUPPORTS 可提示概念分割
    For Promptable Concept Segmentation with text and image exemplar prompts, see SAM 3.
→ SUPPORTS 可提示视觉分割
    SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks
→ SUPPORTS 推理
    In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.
→ SUPPORTS 视频跟踪
    native support for concept segmentation with text prompts, image exemplar prompts, and video tracking
```

**agent**（2 次工具，3 条证据）

```
SAM 3 支持可提示概念分割（PCS，含文本与图像示例提示）和可提示视觉分割（PVS），并保持 SAM 2 的单目标视觉提示分割兼容；跟踪方面通过检测器+跟踪器架构支持视频跟踪，用周期性重新提示处理遮挡与跟踪失败。
```

调用路径：search_node({"query": "SAM 3"}) → expand({"name": "SAM 3", "rels": ["SUPPORTS", "PART_OF", "USES"], "query": "SAM 3 能做哪几类分割和跟踪任务？"})

## A2　SAM 2 靠什么把前面的帧带到后面的帧？

**检索层**（认出：SAM 2，4 条边）

```
SAM 2（Model）
← USES auto_annotate
    Auto-annotation pairs SAM 2 with a pretrained detection model to generate segmentation datasets quickly
→ USES 基于提示的接口
    It uses a flexible prompt-based interface
→ USES 记忆机制
    It uses a memory mechanism to keep track of objects across frames
→ USES 零样本泛化
    SAM 2 can segment objects it has never encountered before, demonstrating strong zero-shot generalization.
```

**agent**（3 次工具，2 条证据）

```
SAM 2 靠记忆机制把前面帧的信息带到后面帧：该机制由记忆编码器、记忆库和记忆注意力模块组成，用于跨帧持续跟踪目标。
```

调用路径：search_node({"query": "SAM 2"}) → expand({"name": "SAM 2", "rels": [], "query": "SAM 2 靠什么把前面的帧带到后面的帧？"}) → expand({"name": "记忆机制", "rels": [], "query": "SAM 2 靠什么把前面的帧带到后面的帧？"})

## A3　YOLOE 做开放词汇检测，底层靠什么？

**检索层**（认出：YOLOE，8 条边）

```
YOLOE（Model）
→ USES LRPC
    Lazy Region-Prompt Contrast (LRPC) matches region embeddings against a built-in 4,585-name vocabulary
→ USES RepRTA
    refines text embeddings from CLIP through a small auxiliary network
→ USES SAVPE
    encodes semantic and activation features from an example box, conditioning the model on objects that look like it
→ USES YOLO26
    Built on the Ultralytics YOLO architectures — YOLOv8, YOLO11 and YOLO26
→ USES YOLOEPESegTrainer
    YOLOEPESegTrainer fuses your class names into the head and fine-tunes from there
→ USES 掩码分支
    Instance segmentation comes from a mask branch on the detection head, as in YOLOv8-Seg
→ USES 文本提示
    which takes the classes as a text prompt, a visual example, or a built-in vocabulary
→ USES 无锚框解耦头
    a neck for multi-scale fusion, and an anchor-free, decoupled head predicting classes and boxes
```

**agent**（3 次工具，3 条证据）

```
YOLOE 的开放词汇检测靠三块：LRPC（Lazy Region-Prompt Contrast）把区域嵌入与内置 4,585 个名称的词表比对；RepRTA 用小型辅助网络精炼 CLIP 的文本嵌入；输入可以是文本提示、视觉示例或内置词表。整体基于 YOLO 架构（YOLOv8/YOLO11/YOLO26）。
```

调用路径：search_node({"query": "YOLOE"}) → expand({"name": "YOLOE", "rels": ["USES", "REQUIRES", "PART_OF", "SUPPORTS"], "query": "YOLOE 做开放词汇检测，底层靠什么？"}) → expand({"name": "LRPC", "rels": ["USES", "REQUIRES", "PART_OF"], "query": "YOLOE 做开放词汇检测，底层靠什么？"})

## A4　跑 track 模式之前至少要有什么，默认能选哪些跟踪器？

**检索层**（认出：跟踪，7 条边）

```
跟踪（Mode）
→ REQUIRES 推理
    it runs on top of predict for Detect, Segment, Pose and OBB models
→ REQUIRES 视频预测器
    SAM 2 and SAM 3 track through their own video predictors
→ REQUIRES 训练好的检测模型
    use a trained Detect, Segment, Pose, or OBB model such as YOLO26n
→ REQUIRES 训练好的模型
    To run the tracker on video streams, use a trained Detect, Segment, Pose, or OBB model
→ REQUIRES 跟踪器 YAML
    Enable one by passing its YAML config file to the `tracker` argument.
← SUPPORTS YOLO27
    YOLO27 Detect, Segment, Pose, and OBB models will also work with Track mode
← SUPPORTS YOLOE
    Every checkpoint below is an instance segmentation model and supports val, predict, export and track.
```

**agent**（3 次工具，3 条证据）

```
跑 track 前需要训练好的 Detect/Segment/Pose/OBB 模型，并通过 tracker 参数传入跟踪器 YAML 配置。内置六种跟踪器：TrackTrack（默认）、BoT-SORT、ByteTrack、OC-SORT、Deep OC-SORT、FastTracker。
```

调用路径：search_node({"query": "track 模式"}) → expand({"name": "跟踪", "rels": ["REQUIRES", "HAS_PARAM", "USES"], "query": "跑 track 模式之前至少要有什么，默认能选哪些跟踪器？"}) → expand({"name": "跟踪器", "rels": ["HAS_PARAM", "USES", "REQUIRES"], "query": "默认能选哪些跟踪器"})

## A5　benchmark 模式量的是哪些指标、在什么格式上比？

**检索层**（认出：基准测试，7 条边）

```
基准测试（Mode）
→ USES ONNX
    Benchmark mode in Ultralytics YOLO26 is used to analyze the speed and accuracy of various export formats
→ USES OpenVINO
    and inference time across different formats like ONNX, OpenVINO, and TensorRT
← USES YOLO26
    Benchmark mode in Ultralytics YOLO26 measures the speed and accuracy of your model across a range of export formats
→ USES accuracy_top1
    accuracy_top1: For image classification.
→ USES mAP50-95
    It provides metrics like model size, mAP50-95 for object detection, and inference time across different hardware setups
→ USES mIoU
    mIoU: For semantic segmentation.
→ USES 导出格式
    Benchmark mode is used to profile the speed and accuracy of various export formats for YOLO.
```

**agent**（2 次工具，3 条证据）

```
benchmark 模式衡量各导出格式的速度与精度：给出模型大小、检测的 mAP50-95 以及不同硬件下的推理时间；比较对象是 PyTorch、ONNX、TensorRT 等导出格式，并用统一的正方形图像尺寸保证公平对比。
```

调用路径：search_node({"query": "benchmark 模式"}) → expand({"name": "基准测试", "rels": [], "query": "benchmark 模式量的是哪些指标、在什么格式上比？"})

## A6　YOLO-NAS 为什么不再更新？用它得装什么？

**检索层**（认出：YOLO-NAS，5 条边）

```
YOLO-NAS（Model）
→ CAUSES 不支持训练
    the `ultralytics` package does not support training it
→ CAUSES 原团队不再更新
    Ultralytics continues to support their use, but no further updates from the original team are expected.
→ CAUSES 无活跃维护
    these models are no longer actively maintained by Deci
→ REQUIRES Python 3.10
    which requires a Python 3.10 environment
→ REQUIRES super-gradients
    YOLO-NAS models need the super-gradients package, which requires a Python 3.10 environment
```

**agent**（2 次工具，3 条证据）

```
YOLO-NAS 由 Deci 原团队开发，该团队已不再更新、模型无活跃维护，Ultralytics 仅继续支持使用。使用它需安装 super-gradients 包，并要求 Python 3.10 环境；ultralytics 包不支持训练它。
```

调用路径：search_node({"query": "YOLO-NAS"}) → expand({"name": "YOLO-NAS", "rels": [], "query": "YOLO-NAS 为什么不再更新？用它得装什么？"})

## B1　检测结果出来标签是空的，是怎么回事？

**检索层**（认出：检测结果标签为空，3 条边）

```
检测结果标签为空（Pitfall）
← CAUSES 空字符串背景类别
    so its detections come back with an empty label
← SOLVES classes
    Pass classes=[0, 1] at prediction time to keep only your real classes.
← SOLVES classes parameter
    Pass `classes=[0, 1]` at prediction time to keep only your real classes.
```

**agent**（3 次工具，2 条证据）

```
图里给出的原因是：模型存在一个「空字符串背景类别」，检测结果因此带出空标签。解决办法是在预测时传 classes=[0, 1]，只保留真实类别。
```

调用路径：search_node({"query": "检测结果标签为空"}) → expand({"name": "检测结果标签为空", "rels": [], "query": "检测结果出来标签是空的，是怎么回事？"}) → expand({"name": "空字符串背景类别", "rels": [], "query": "检测结果出来标签是空的，是怎么回事？"})

## B2　报 TypeError: SimpleTokenizer object is not callable，怎么修？

**检索层**（认出：SimpleTokenizer 类型错误，3 条边）

```
SimpleTokenizer 类型错误（Pitfall）
← CAUSES clip 包错误
    If you get the above error during prediction, it means you have the incorrect clip package installed.
← SOLVES ultralytics CLIP 包
    Install the correct clip package by running the following
← SOLVES 正确的 clip 包
    Install the correct `clip` package by running the following
```

**agent**（2 次工具，3 条证据）

```
这个 TypeError 是因为装了错误的 clip 包。修复方法是卸载后安装正确的 clip 包（官方文档给出对应安装命令），装对后 SimpleTokenizer 就能正常调用。
```

调用路径：search_node({"query": "SimpleTokenizer"}) → expand({"name": "SimpleTokenizer 类型错误", "rels": [], "query": "报 TypeError: SimpleTokenizer object is not callable，怎么修？"})

## B3　YOLO12 有哪几条已知问题？

**检索层**（认出：YOLO12，11 条边）

```
YOLO12（Model）
→ CAUSES CPU 吞吐量较低
    slower CPU throughput due to its heavy attention blocks
→ CAUSES 任务权重缺失
    no pretrained .pt files are currently available for them
→ CAUSES 显存占用升高
    elevated memory consumption, and slower CPU throughput due to its heavy attention blocks
→ CAUSES 训练不稳定
    YOLO12 remains a community-driven release that may exhibit training instability
→ COMPARES_WITH RT-DETR
    YOLO12s offers a +1.5% mAP improvement and a +42% speed increase
→ COMPARES_WITH YOLO11
    YOLO12 improves accuracy at all model scales compared to prior YOLO models like YOLOv10 and YOLO11
→ REQUIRES 从 YAML 配置训练
    those variants support training from scratch from the .yaml config
→ USES FlashAttention
    Using FlashAttention to minimize memory access overhead
→ USES R-ELAN
    An improved feature aggregation module based on ELAN
→ USES 以注意力为中心的架构
    introduces an attention-centric ar
```

**agent**（2 次工具，3 条证据）

```
YOLO12 的已知问题主要有：训练不稳定（社区驱动版本）；因注意力模块较重导致 CPU 吞吐量较低、显存占用升高；部分任务变体缺少预训练 .pt 权重，只能从 YAML 从头训练。
```

调用路径：search_node({"query": "YOLO12"}) → expand({"name": "YOLO12", "rels": [], "query": "YOLO12 有哪几条已知问题？"})

## B4　RT-DETR 的 num_queries 调小会怎样？

**检索层**（认出：num_queries，1 条边）

```
num_queries（Parameter）
← HAS_PARAM RT-DETR
    Reduce object queries (default: 300)
```

**agent**（3 次工具，2 条证据）

```
RT-DETR 的 num_queries 默认 300，调小（减少 object queries）会降低 mAP；官方建议在部署前于自己的数据集上验证这一取舍。
```

调用路径：search_node({"query": "RT-DETR"}) → expand({"name": "RT-DETR", "rels": ["HAS_PARAM"], "query": "RT-DETR 的 num_queries 调小会怎样？"}) → expand({"name": "num_queries", "rels": [], "query": "RT-DETR 的 num_queries 调小会怎样？"})

## B5　SAM 3 为什么不能像普通模型那样一句 init 就跑？

**检索层**（认出：SAM 3，6 条边）

```
SAM 3（Model）
→ CAUSES 手动下载权重
    SAM 3 weights (`sam3.pt`) are **not automatically downloaded**.
→ CAUSES 算力需求高
    Larger and slower than specialized detection models like YOLO
→ CAUSES 组合推理能力有限
    compositional reasoning is limited without MLLM assistance
→ REQUIRES 手动下载权重
    Unlike other Ultralytics models, SAM 3 weights (sam3.pt) are not automatically downloaded.
→ REQUIRES 推理
    In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.
→ REQUIRES 模型权重
    You must first request access for the model weights
```

**agent**（3 次工具，3 条证据）

```
因为 SAM 3 的权重不会自动下载，且必须先申请访问权限才能拿到模型权重，所以不能像普通模型那样一句 init 就跑；此外它通过 predict 模式运行，视频跟踪还需专用 predictor。
```

调用路径：search_node({"query": "SAM 3"}) → expand({"name": "SAM 3", "rels": ["REQUIRES", "USES", "HAS_PARAM"], "query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？"}) → expand({"name": "模型权重", "rels": ["REQUIRES", "CAUSES"], "query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？"})

## B6　加了视觉提示（框/点）以后，为什么只分割到那一个物体？

**检索层**（认出：仅分割指定目标，2 条边）

```
仅分割指定目标（Pitfall）
← CAUSES 视觉提示
    will segment only the specific object at that location, just like SAM 2
← SOLVES SAM3SemanticPredictor
    To segment all instances of a concept, use SAM3SemanticPredictor with text or exemplar prompts as shown above.
```

**agent**（2 次工具，2 条证据）

```
因为视觉提示（框/点）的作用就是指定位置：图里写明它会让模型只分割该位置上的那个特定物体，效果与 SAM 2 相同。它本身不携带你的类别标签，所以只锁定目标而不扩散到其他物体。
```

调用路径：search_node({"query": "视觉提示 框 点 分割"}) → expand({"name": "视觉提示", "rels": [], "query": "加了视觉提示（框/点）以后，为什么只分割到那一个物体？"})

## 合计

- 题目 12 道
- agent 工具调用 30 次，平均 2.5 次/题
- 检索层没有一次模型调用

判分栏留空，等人工填。
