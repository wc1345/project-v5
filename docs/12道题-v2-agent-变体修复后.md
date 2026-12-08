# 12 道题 · agent 入口

LangGraph `create_react_agent` + 检索层的三个工具（find_entity / neighbors_of / path_between）。
模型 deepseek-chat，temperature=0。

## A1

**问**：SAM 3 能做哪几类分割和跟踪任务？

**工具调用**：2 次

```
find_entity({"query": "SAM 3 能做哪几类分割和跟踪任务？"})
neighbors_of({"name": "SAM 3", "query": "SAM 3 能做哪几类分割和跟踪任务？", "rels": "SUPPORTS,SOLVES"})
```

**答**：

```
SAM 3 支持的分割与跟踪任务如下：

**分割类**
1. **可提示概念分割（PCS, Promptable Concept Segmentation）**——「SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks」；「For Promptable Concept Segmentation with text and image exemplar prompts, see SAM 3.」
2. **可提示视觉分割（PVS, Promptable Visual Segmentation）**——同上句原文。
3. **单目标分割**——「SAM 3 maintains full backward compatibility with SAM 2's visual prompting for single-object segmentation」，即完全兼容 SAM 2 的视觉提示单目标分割。
4. **可提示分割（作为任务族）**——「Pick a specialized family only when you need promptable segmentation (SAM 3)」。
5. **目标计数（基于分割所有实例）**——「SAM 3 provides accurate counting by segmenting all instances」。

**跟踪类**
6. **视频跟踪**——「native support for concept segmentation with text prompts, image exemplar prompts, and video tracking」；「In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.」

概括：提示方式上支持文本提示、图像示例提示和视觉提示；任务上覆盖概念分割、视觉分割、单目标分割、实例级计数，以及视频中的跟踪。
```

## A2

**问**：SAM 2 靠什么把前面的帧带到后面的帧？

**工具调用**：2 次

```
find_entity({"query": "SAM 2"})
neighbors_of({"name": "SAM 2", "query": "SAM 2 靠什么把前面的帧带到后面的帧？", "rels": "USES,REQUIRES"})
```

**答**：

```
**结论：SAM 2 靠「记忆机制」（memory mechanism）跨帧跟踪对象，把前面帧的信息带到后面的帧。**

依据：
- [USES] SAM 2 → 记忆机制：It uses a memory mechanism to keep track of objects across frames（出处：Key Features）

另外，与跨帧使用相关的还有：
- [USES] SAM 2 → 基于提示的接口：It uses a flexible prompt-based interface（出处：Key Features）
- [REQUIRES] SAM2DynamicInteractivePredictor → SAM 2：The SAM2DynamicInteractivePredictor is designed to work with SAM 2 models（出处：Dynamic Interactive Segment and Track）

图里没有更细的说明（比如记忆编码器、记忆库之类的具体组件），只有上面这条「记忆机制」的原文。
```

## A3

**问**：YOLOE 做开放词汇检测，底层靠什么？

**工具调用**：3 次

```
find_entity({"query": "YOLOE 做开放词汇检测，底层靠什么？"})
neighbors_of({"name": "YOLOE", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "USES,REQUIRES,SUPPOR)
neighbors_of({"name": "开放词汇检测", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "USES,REQUIRES,SUPPO)
```

**答**：

```
**结论：YOLOE 的开放词汇能力底层靠三条技术路径——文本提示（RepRTA 用 CLIP 文本嵌入）、视觉提示（SAVPE）、以及内置词表（LRPC 对比 4,585 个名称）；整体架构建立在 YOLO26 等 Ultralytics YOLO 架构上。**

依据（均来自 YOLOE 节点的原文）：

1. **文本提示 + CLIP 文本嵌入精修（RepRTA）**
   - 「which takes the classes as a text prompt, a visual example, or a built-in vocabulary」（Models）
   - 「RepRTA refines text embeddings from CLIP through a small auxiliary network」（Architecture Overview）

2. **视觉示例提示（SAVPE）**
   - 「SAVPE encodes semantic and activation features from an example box, conditioning the model on objects that look like it」（Architecture Overview）

3. **内置词表对比（LRPC）**
   - 「Lazy Region-Prompt Contrast (LRPC) matches region embeddings against a built-in 4,585-name vocabulary」（Architecture Overview）

4. **底层检测架构**
   - 「Built on the Ultralytics YOLO architectures — YOLOv8, YOLO11 and YOLO26」（YOLOE Open-Vocabulary Detection & Segmentation）
   - 「a neck for multi-scale fusion, and an anchor-free, decoupled head predicting classes and boxes」（Architecture Overview）
   - 分割能力：「Instance segmentation comes from a mask branch on the detection head, as in YOLOv8-Seg」（Architecture Overview）

5. **训练侧融合类名**
   - 「YOLOEPESegTrainer fuses your class names into the head and fine-tunes from there」（Usage Examples）

补充：开放词汇检测这一任务节点上，YOLOE 与 YOLO-World 并列被列为支持者——「open-vocabulary detection (YOLOE, YOLO-World)」（Featured Models）。
```

## A4

**问**：跑 track 模式之前至少要有什么，默认能选哪些跟踪器？

**工具调用**：8 次

```
find_entity({"query": "track 模式"})
find_entity({"query": "跟踪器"})
neighbors_of({"name": "跟踪", "rels": "REQUIRES", "query": "跑 track 模式之前至少要有什么，默认能选哪些跟踪器？"})
neighbors_of({"name": "跟踪器", "query": "跑 track 模式之前至少要有什么，默认能选哪些跟踪器？"})
neighbors_of({"name": "跟踪器", "query": "默认能选哪些跟踪器，内置跟踪器有哪些", "rels": "COMPARES_WITH,PART_OF"})
find_entity({"query": "内置跟踪器 BoT-SORT ByteTrack"})
neighbors_of({"name": "BoT-SORT", "query": "默认能选哪些跟踪器"})
neighbors_of({"name": "ByteTrack", "query": "默认能选哪些跟踪器"})
```

**答**：

```
**结论**

跑 track 模式前，至少要有：一个训练好的模型（Detect / Segment / Pose / OBB 之一，如 YOLO26n），以及一个跟踪器 YAML 配置文件（通过 `tracker` 参数传入）。track 是建立在 predict 之上的。

默认可选的内置跟踪器共六个：**TrackTrack（默认）**、BoT-SORT、ByteTrack、OC-SORT、Deep OC-SORT、FastTracker。

**依据**

前提条件：
- 「To run the tracker on video streams, use a trained Detect, Segment, Pose, or OBB model」（Quick Start）
- 「use a trained Detect, Segment, Pose, or OBB model such as YOLO26n」（Quick Start）
- 「Enable one by passing its YAML config file to the `tracker` argument.」（Supported Trackers）
- 「it runs on top of predict for Detect, Segment, Pose and OBB models」（Featured Models）
- 「SAM 2 and SAM 3 track through their own video predictors」（Featured Models）——SAM 系列走自己的 video predictor，不是这套 YAML 跟踪器

可选跟踪器：
- 「It includes six trackers: TrackTrack (default), BoT-SORT, ByteTrack, OC-SORT, Deep OC-SORT, and FastTracker.」（Track）
- 「Ultralytics YOLO ships with six built-in trackers.」（Supported Trackers）
- 「Swap to another tracker by changing the tracker argument.」（Quick Start）
- 「the tracker is created at inference time by model.track()」（FAQ）

补充细节（图上有的）：
- BoT-SORT：「extends ByteTrack with camera-motion compensation and optional ReID」（Tracker Details）
- ByteTrack：「It uses linear Kalman + IoU with a two-stage association」（Tracker Details）
- FastTracker：「occlusion-aware ByteTrack variant with Kalman rollback」（Supported Trackers）
```

## A5

**问**：benchmark 模式量的是哪些指标、在什么格式上比？

**工具调用**：2 次

```
find_entity({"query": "benchmark 模式量的是哪些指标、在什么格式上比？"})
neighbors_of({"name": "基准测试", "query": "benchmark 模式量的是哪些指标、在什么格式上比？"})
```

**答**：

```
**结论：** benchmark 模式衡量的是**速度（speed）和精度（accuracy）**，比较对象是**各种导出格式（export formats）**，例如 PyTorch、ONNX、TensorRT 等。

**依据：**

1. 衡量指标与比较对象：「Benchmark mode is used to profile the speed and accuracy of various export formats for YOLO.」（出处：Benchmark）
2. 具体指标包括模型大小、检测 mAP50-95、推理时间：「It provides metrics like model size, mAP50-95 for object detection, and inference time across different hardware setups」（出处：FAQ）
3. 在 YOLO26 中的表述：「Benchmark mode in Ultralytics YOLO26 measures the speed and accuracy of your model across a range of export formats」（出处：Introduction）
4. 参与比较的格式举例：「YOLOv8 models can be benchmarked for speed and accuracy across export formats such as PyTorch, ONNX, and TensorRT.」（出处：FAQ）
5. 公平比较的前提：PyTorch 与各导出格式使用同一方形图像尺寸：「Benchmark mode uses the same square image size across PyTorch and exported formats for fair comparison.」（出处：FAQ）
6. 运行前提：需先安装导出依赖，避免缺包：「Install Ultralytics with export dependencies before benchmarking to avoid missing packages.」（出处：Usage Examples）

补充：结果被截断（共 20 条，显示 12 条），以上是显示部分中与「指标 / 比较格式」直接相关的条目；其余多为参数类（imgsz、quantize、device、verbose）与模型支持关系。
```

## A6

**问**：YOLO-NAS 为什么不再更新？用它得装什么？

**工具调用**：3 次

```
find_entity({"query": "YOLO-NAS 为什么不再更新"})
find_entity({"query": "用 YOLO-NAS 得装什么"})
neighbors_of({"name": "YOLO-NAS", "rels": "CAUSES,SOLVES,REQUIRES", "query": "YOLO-NAS 为什么不再更)
```

**答**：

```
**结论**

**为什么不再更新：** 因为 YOLO-NAS 的原开发方 Deci 已停止维护，原团队不再发布更新；Ultralytics 只是继续支持这些模型的使用，不接手后续更新。

**用它得装什么：** 需要 `super-gradients` 包，并且它要求 Python 3.10 环境。另外要注意，`ultralytics` 包本身不支持训练 YOLO-NAS。

**依据（原文）**

不再更新：
1. [CAUSES] 原团队不再更新：Ultralytics continues to support their use, but no further updates from the original team are expected.（出处：YOLO-NAS Object Detection | Ultralytics）
2. [CAUSES] 无活跃维护：these models are no longer actively maintained by Deci（出处：YOLO-NAS Object Detection | Ultralytics）

安装前提：
3. [REQUIRES] super-gradients：YOLO-NAS models need the super-gradients package, which requires a Python 3.10 environment（出处：Usage Examples）
4. [REQUIRES] Python 3.10：which requires a Python 3.10 environment（出处：Usage Examples）

附带限制：
5. [CAUSES] 不支持训练：the `ultralytics` package does not support training it（出处：Usage Examples）
```

## B1

**问**：检测结果出来标签是空的，是怎么回事？

**工具调用**：4 次

```
find_entity({"query": "检测结果出来标签是空的"})
find_entity({"query": "标签为空 没有检测到目标"})
neighbors_of({"name": "检测结果标签为空", "query": "检测结果出来标签是空的，是怎么回事？", "rels": "CAUSES,SOLVES,REQUI)
neighbors_of({"name": "标签为空", "query": "检测结果出来标签是空的，是怎么回事？", "rels": "CAUSES,SOLVES,REQUIRES")
```

**答**：

```
**结论：** 你的模型里有一个类别名是空字符串，也就是“背景类别”。它作为独立类别留在 `model.names` 里，所以检测到它时，返回的标签就是空的。解决办法是在预测时用 `classes` 参数只保留真实类别。

**依据：**

1. 原因：空字符串背景类别（Concept）
   - “so its detections come back with an empty label”（出处：Usage Examples）
   - “The empty string stays in `model.names` as a class of its own, including in any model you save”（出处：Usage Examples）

2. 解决：`classes` 参数（Parameter）
   - “Pass classes=[0, 1] at prediction time to keep only your real classes.”（出处：Usage Examples）
   - “Pass `classes=[0, 1]` at prediction time to keep only your real classes.”（出处：Usage Examples）

补充一点：这个空类别会跟着模型一起被保存下来，所以只改推理代码不够，保存出来的模型里仍然带着它。
```

## B2

**问**：报 TypeError: SimpleTokenizer object is not callable，怎么修？

**工具调用**：3 次

```
find_entity({"query": "TypeError: SimpleTokenizer object is not callable"})
find_entity({"query": "SimpleTokenizer"})
neighbors_of({"name": "SimpleTokenizer 类型错误", "rels": "CAUSES,SOLVES,REQUIRES", "query": "报 T)
```

**答**：

```
**结论：** 这个 `TypeError: SimpleTokenizer object is not callable` 是装错了 `clip` 包导致的；解决办法是卸载后安装正确的 `clip` 包。

**依据（原文）：**

1. 原因 —— `[CAUSES] clip 包错误（Concept）`：it means you have the incorrect `clip` package installed（出处：Installation）
2. 修法 —— `[SOLVES] 正确的 clip 包（Concept）`：Install the correct `clip` package by running the following（出处：Installation）

补充说明：图上这两条边只给出了「装错 clip 包 → 报这个错」和「装正确的 clip 包 → 解决」这两层关系，具体的安装命令原文里只写到 "by running the following"，没有把命令本身列出来，所以这里不替你补命令。
```

## B3

**问**：YOLO12 有哪几条已知问题？

**工具调用**：2 次

```
find_entity({"query": "YOLO12 有哪几条已知问题？"})
neighbors_of({"name": "YOLO12", "rels": "CAUSES,SOLVES", "query": "YOLO12 有哪几条已知问题？"})
```

**答**：

```
YOLO12 在图上有 5 条已知问题（Pitfall），都挂在 CAUSES 边上：

1. **训练不稳定**：YOLO12 remains a community-driven release that may exhibit training instability（出处：Overview）
2. **CPU 吞吐量较低**：slower CPU throughput due to its heavy attention blocks（出处：Overview）
3. **显存占用升高**：elevated memory consumption, and slower CPU throughput due to its heavy attention blocks（出处：Overview）
4. **任务权重缺失**：no pretrained `.pt` files are currently available for them（出处：Supported Tasks and Modes）
5. **分割、姿态、分类和 OBB 无预训练权重**：no pretrained .pt files are currently available for them（出处：Supported Tasks and Modes）

其中第 2、3 条同源于「heavy attention blocks」这一原因；第 4、5 条是同一句原文（`no pretrained .pt` 文件目前不可用）在图上的两个落点，实质是同一个问题。
```

## B4

**问**：RT-DETR 的 num_queries 调小会怎样？

**工具调用**：4 次

```
find_entity({"query": "RT-DETR 的 num_queries 调小会怎样"})
find_entity({"query": "num_queries"})
neighbors_of({"name": "num_queries", "rels": "HAS_PARAM,CAUSES,SOLVES,REQUIRES", "query": "RT)
path_between({"a": "RT-DETR", "b": "num_queries"})
```

**答**：

```
**结论：把 RT-DETR 的 num_queries 调小，会导致 mAP 偏低。**

依据（原文）：

1. **num_queries 是 RT-DETR 的一个参数，默认值为 300**：`RT-DETR -[HAS_PARAM]-> num_queries`，原文「Reduce object queries (default: 300)」（出处：Usage Examples）。
2. **调小会拉低 mAP**：`num_queries -[CAUSES]-> mAP 偏低（Pitfall）`，原文「Both settings can lower mAP — validate the trade-off on your dataset before deployment.」（出处：Usage Examples）。

补充说明：原文用的是「Both settings」，说明这条 pitfall 同时覆盖两种设置，其中一种就是减少 object queries；文档建议在部署前先在自己的数据集上验证这一取舍。至于具体该调到多少、能省多少显存或延迟，图上没有给出，我不做推测。
```

## B5

**问**：SAM 3 为什么不能像普通模型那样一句 init 就跑？

**工具调用**：3 次

```
find_entity({"query": "SAM 3"})
find_entity({"query": "一句 init 就跑"})
neighbors_of({"name": "SAM 3", "query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？", "rels": "REQUIRES,CA)
```

**答**：

```
**结论：** 图上给出的原因主要是「权重不会自动下载」——SAM 3 不像其他 Ultralytics 模型那样开箱即用，必须先申请访问权限、手动下载 `sam3.pt`，所以不能一句 init 就跑起来。

**依据：**

1. 权重不自动下载（这是最直接的原因）：
   - 「SAM 3 weights (`sam3.pt`) are **not automatically downloaded**.」（CAUSES → 手动下载权重，出处：Installation）
   - 「Unlike other Ultralytics models, SAM 3 weights (sam3.pt) are not automatically downloaded.」（REQUIRES → 手动下载权重，出处：Installation）

2. 需要先申请权重访问权限：
   - 「You must first request access for the model weights」（REQUIRES → 模型权重，出处：Installation）

3. 运行方式上也有额外要求：在 Ultralytics 里 SAM 3 走 predict 模式，视频跟踪还要用专门的 video predictors：
   - 「In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.」（REQUIRES → 推理（Mode），出处：Overview）

另外两条是使用上的代价，不是「不能 init」的直接原因，但一并列出：
- 「Larger and slower than specialized detection models like YOLO」（CAUSES → 算力需求高，出处：Limitations）
- 「compositional reasoning is limited without MLLM assistance」（CAUSES → 组合推理能力有限，出处：Limitations）

补充说明：你问题里的「一句 init 就跑」这个说法在图上没有对应节点，所以上面是按 SAM 3 节点的 REQUIRES / CAUSES 边来回答的。
```

## B6

**问**：加了视觉提示（框/点）以后，为什么只分割到那一个物体？

**工具调用**：4 次

```
find_entity({"query": "视觉提示（框/点）"})
find_entity({"query": "只分割到那一个物体"})
path_between({"a": "视觉提示", "b": "仅分割指定目标"})
neighbors_of({"name": "仅分割指定目标", "query": "加了视觉提示（框/点）以后，为什么只分割到那一个物体？", "rels": "CAUSES,REQU)
```

**答**：

```
**结论：这是视觉提示（框/点）的设计行为，并非缺陷。** 视觉提示（框/点）会**只分割该位置上的那一个特定物体**，效果与 SAM 2 一致；如果你想要的是「分割某个概念的所有实例」，那就不该用视觉提示，而应改用 `SAM3SemanticPredictor` 配合文本提示或示例提示。

依据：

1. 视觉提示 → 仅分割指定目标（CAUSES）：「will segment only the specific object at that location, just like SAM 2」（出处：How to Use SAM 3: Versatility in Concept Segmentation）
2. 仅分割指定目标 ← 视觉提示（Concept）（CAUSES）：「will segment only the specific object at that location, just like SAM 2」（出处：How to Use SAM 3: Versatility in Concept Segmentation）
3. 仅分割指定目标 ← SAM3SemanticPredictor（Concept）（SOLVES）：「To segment all instances of a concept, use SAM3SemanticPredictor with text or exemplar prompts as shown above.」（出处：How to Use SAM 3: Versatility in Concept Segmentation）

也就是说：框/点这类视觉提示的作用范围就是「该位置的那一个物体」；要覆盖同一概念的全部实例，需要换成 `SAM3SemanticPredictor` 加文本或示例提示。
```

**合计工具调用 40 次**
