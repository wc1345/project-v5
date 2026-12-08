# 12 道题 · agent 入口

LangGraph `create_react_agent` + 检索层的三个工具（find_entity / neighbors_of / path_between）。
模型 deepseek-chat，temperature=0。

## A1

**问**：SAM 3 能做哪几类分割和跟踪任务？

**工具调用**：2 次

```
find_entity({"query": "SAM 3 能做哪几类分割和跟踪任务？"})
neighbors_of({"name": "SAM 3", "query": "SAM 3 能做哪几类分割和跟踪任务？", "rels": "SUPPORTS,SOLVES,USES")
```

**答**：

```
SAM 3 支持的分割与跟踪任务如下：

**分割类**
1. **可提示概念分割（PCS, Promptable Concept Segmentation）**——支持文本提示和图像示例提示：「For Promptable Concept Segmentation with text and image exemplar prompts, see SAM 3.」
2. **可提示视觉分割（PVS, Promptable Visual Segmentation）**——「SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks」
3. **单目标分割**——保持与 SAM 2 视觉提示的完全向后兼容：「SAM 3 maintains full backward compatibility with SAM 2's visual prompting for single-object segmentation」
4. 总体上属于**可提示分割**家族：「Pick a specialized family only when you need promptable segmentation (SAM 3)」

**跟踪类**
5. **视频跟踪**——原生支持文本提示、图像示例提示的概念分割以及视频跟踪：「native support for concept segmentation with text prompts, image exemplar prompts, and video tracking」
6. 运行方式上，跟踪通过专用视频预测器实现：「In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.」

**支撑机制（与跟踪鲁棒性相关）**
- 检测器与跟踪器共享 Perception Encoder 视觉骨干：「SAM 3 consists of a detector and tracker that share a Perception Encoder (PE) vision backbone.」
- 用 masklet 检测分数和周期性重新提示来应对遮挡、拥挤场景和跟踪失败：「Uses masklet detection scores and periodic re-prompting to handle occlusions, crowded scenes, and tracking failures」
- 可由 MLLM 提出简单名词短语查询交给 SAM 3：「The MLLM proposes simple noun phrase queries to SAM 3」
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

另外，与跨帧跟踪相关的还有一条：
- [REQUIRES] SAM2DynamicInteractivePredictor → SAM 2：The SAM2DynamicInteractivePredictor is designed to work with SAM 2 models（出处：Dynamic Interactive Segment and Track）——这是做「动态交互式分割与跟踪」的配套预测器，但图上没有说明它内部如何传递帧间信息。

图里没有更细的说明（比如记忆编码器、记忆库之类的具体组件），只有上面这条「记忆机制」的原文。
```

## A3

**问**：YOLOE 做开放词汇检测，底层靠什么？

**工具调用**：3 次

```
find_entity({"query": "YOLOE 做开放词汇检测"})
neighbors_of({"name": "YOLOE", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "REQUIRES,USES,SUPPOR)
neighbors_of({"name": "开放词汇检测", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "REQUIRES,USES,SUPPO)
```

**答**：

```
**结论：YOLOE 的开放词汇能力底层靠三样东西——CLIP 文本嵌入（经 RepRTA 精修）、SAVPE 视觉提示编码，以及文本/视觉/内置词表三种提示方式；模型本身建在 YOLOv8 / YOLO11 / YOLO26 架构上。**

依据（原文）：

1. **文本侧：CLIP + RepRTA**
   - [USES] RepRTA：「refines text embeddings from CLIP through a small auxiliary network」（Architecture Overview）
2. **视觉侧：SAVPE**
   - [USES] SAVPE：「encodes semantic and activation features from an example box, conditioning the model on objects that look like it」（Architecture Overview）
3. **提示入口：三种方式**
   - [USES] 文本提示：「which takes the classes as a text prompt, a visual example, or a built-in vocabulary」（Models）
4. **底座架构**
   - [USES] YOLO26：「Built on the Ultralytics YOLO architectures — YOLOv8, YOLO11 and YOLO26」（YOLOE Open-Vocabulary Detection & Segmentation | Ultralytics）
   - [USES] 无 NMS 端到端检测头：「YOLOE-26 keeps YOLO26's optional NMS-free end-to-end (e2e) head」（YOLOE-26: Open-Vocabulary Detection and Segmentation）
   - [USES] 掩码分支：「Instance segmentation comes from a mask branch on the detection head, as in YOLOv8-Seg」（Architecture Overview）
5. **能力定位**
   - [SUPPORTS] 开放词汇检测：「open-vocabulary detection (YOLOE, YOLO-World)」（Featured Models）
   - [SUPPORTS] 实例分割：「is an open-vocabulary detection and instance segmentation model」（YOLOE Open-Vocabulary Detection & Segmentation | Ultralytics）

补充（运行前提，非算法底层）：[REQUIRES] ultralytics 8.4.0：「The YOLOE-26 checkpoints require ultralytics 8.4.0 or newer」；[REQUIRES] 4-8 GB 显存的 NVIDIA GPU：「Inference needs an NVIDIA GPU with 4-8 GB of VRAM」。

注：YOLOE 节点共 14 条边，本次只显示了 12 条（截断），未显示的两条未纳入上述回答。
```

## A4

**问**：跑 track 模式之前至少要有什么，默认能选哪些跟踪器？

**工具调用**：7 次

```
find_entity({"query": "track 模式"})
find_entity({"query": "跟踪器 tracker"})
neighbors_of({"name": "跟踪", "rels": "REQUIRES", "query": "跑 track 模式之前至少要有什么"})
neighbors_of({"name": "跟踪器", "query": "默认能选哪些跟踪器"})
neighbors_of({"name": "跟踪器", "rels": "COMPARES_WITH,PART_OF", "query": "默认能选哪些跟踪器，内置跟踪器列表"})
neighbors_of({"name": "YOLO", "rels": "USES", "query": "内置的六个跟踪器有哪些"})
neighbors_of({"name": "跟踪器 YAML", "query": "默认能选哪些跟踪器，跟踪器 YAML 配置文件"})
```

**答**：

```
**结论**

**跑 track 模式的前提（至少要有）：**
1. 一个训练好的模型，且必须是 Detect、Segment、Pose 或 OBB 这几类之一（例如 YOLO26n）。
2. 跟踪器 YAML 配置文件：通过 `tracker` 参数传入 YAML 才能启用某个跟踪器。
3. 它建立在 predict 之上运行（对 Detect/Segment/Pose/OBB 模型而言）。

**默认能选哪些跟踪器：** 图上只说明 Ultralytics YOLO 内置了 **六个** 跟踪器，但没有列出这六个的具体名字；具体选哪个靠传入对应的 YAML 配置文件。

**依据（原文）**
- 「To run the tracker on video streams, use a trained Detect, Segment, Pose, or OBB model」｜出处：Quick Start
- 「use a trained Detect, Segment, Pose, or OBB model such as YOLO26n」｜出处：Quick Start
- 「Enable one by passing its YAML config file to the `tracker` argument.」｜出处：Supported Trackers
- 「it runs on top of predict for Detect, Segment, Pose and OBB models」｜出处：Featured Models
- 「Ultralytics YOLO ships with six built-in trackers.」｜出处：Supported Trackers
- 「Swap to another tracker by changing the tracker argument.」｜出处：Quick Start
- 「the tracker is created at inference time by model.track()」｜出处：FAQ

补充：SAM 2 / SAM 3 走的是自己的 video predictor（「SAM 2 and SAM 3 track through their own video predictors」｜出处：Featured Models），不属于上面这套 YAML 跟踪器机制。六个内置跟踪器的具体名称在图上没有展开。
```

## A5

**问**：benchmark 模式量的是哪些指标、在什么格式上比？

**工具调用**：3 次

```
find_entity({"query": "benchmark 模式量的是哪些指标、在什么格式上比？"})
find_entity({"query": "benchmark 模式"})
neighbors_of({"name": "基准测试", "query": "benchmark 模式量的是哪些指标、在什么格式上比？"})
```

**答**：

```
**结论：** benchmark 模式衡量的是**速度（speed）和精度（accuracy）**，比较对象是**各种导出格式（export formats）**，例如 PyTorch、ONNX、TensorRT 等。

**依据：**

1. 衡量指标与比较对象：「Benchmark mode is used to profile the speed and accuracy of various export formats for YOLO.」（出处：Benchmark）
2. 具体指标包括模型大小、检测的 mAP50-95、不同硬件下的推理时间：「It provides metrics like model size, mAP50-95 for object detection, and inference time across different hardware setups」（出处：FAQ）
3. 比较的格式举例：「YOLOv8 models can be benchmarked for speed and accuracy across export formats such as PyTorch, ONNX, and TensorRT.」（出处：FAQ）
4. 公平比较的前提：PyTorch 与各导出格式使用同一方形图像尺寸：「Benchmark mode uses the same square image size across PyTorch and exported formats for fair comparison.」（出处：FAQ）
5. 运行前提：需先安装导出依赖，避免缺包：「Install Ultralytics with export dependencies before benchmarking to avoid missing packages.」（出处：Usage Examples）
6. 可调参数：model、data、imgsz、quantize、device、verbose、format：「Arguments such as model, data, imgsz, quantize, device, verbose, and format let you tailor benchmarks to your needs」（出处：Arguments）

注：该节点共 20 条关系，本次只显示了 12 条；其余边（如与 YOLO26 的 SUPPORTS 关系等）未展开，如需完整清单可缩小关系类型再查。
```

## A6

**问**：YOLO-NAS 为什么不再更新？用它得装什么？

**工具调用**：4 次

```
find_entity({"query": "YOLO-NAS 为什么不再更新"})
find_entity({"query": "用 YOLO-NAS 得装什么"})
neighbors_of({"name": "YOLO-NAS", "rels": "CAUSES,SOLVES", "query": "YOLO-NAS 为什么不再更新"})
neighbors_of({"name": "YOLO-NAS", "rels": "REQUIRES,USES", "query": "用 YOLO-NAS 得装什么"})
```

**答**：

```
## 结论

**为什么不再更新：** YOLO-NAS 已停止更新，原因是原团队（Deci）不再维护它；Ultralytics 仍支持使用这些模型，但不再期待原团队提供更新。另外，`ultralytics` 包本身不支持训练它。

**用它得装什么：** 需要安装 `super-gradients` 包，并且它要求 Python 3.10 环境。

## 依据

不再更新的原因（CAUSES）：
1. 「Ultralytics continues to support their use, but no further updates from the original team are expected.」（出处：YOLO-NAS Object Detection | Ultralytics）
2. 「these models are no longer actively maintained by Deci」（出处：YOLO-NAS Object Detection | Ultralytics）
3. 「the `ultralytics` package does not support training it」（出处：Usage Examples）

使用前提（REQUIRES）：
4. 「YOLO-NAS models need the super-gradients package, which requires a Python 3.10 environment」（出处：Usage Examples）
5. 「which requires a Python 3.10 environment」（出处：Usage Examples）

补充（USES，说明它靠什么工作，不是安装依赖）：
6. 「YOLO-NAS uses advanced training schemes and post-training quantization to improve performance」（出处：Overview）
7. 「YOLO-NAS uses AutoNAC optimization and is pretrained on datasets such as COCO, Objects365, and Roboflow 100」（出处：Overview）
8. 「YOLO-NAS is an object detection model produced by Neural Architecture Search」（出处：Overview）
9. 「When converted to its INT8 quantized version, the model loses little accuracy」（出处：Overview）
```

## B1

**问**：检测结果出来标签是空的，是怎么回事？

**工具调用**：4 次

```
find_entity({"query": "检测结果标签是空的"})
find_entity({"query": "检测结果"})
neighbors_of({"name": "标签为空", "query": "检测结果出来标签是空的，是怎么回事？", "rels": "CAUSES,SOLVES,REQUIRES")
neighbors_of({"name": "结果", "query": "检测结果出来标签是空的，是怎么回事？", "rels": "CAUSES,SOLVES,REQUIRES"})
```

**答**：

```
**结论：** 标签为空，是因为检测框落在了「空字符串背景类别」上——这个类别的名字就是空字符串，所以它的检测结果回来时标签是空的。解决办法是在预测时用 `classes` 参数只保留你真正的类别。

**依据：**

1. 原因（CAUSES）：
   - 「空字符串背景类别（Concept）」→「标签为空」：*so its detections come back with an empty label*（出处：Usage Examples）

2. 解决办法（SOLVES）：
   - 「classes（Parameter）」→「标签为空」：*Pass classes=[0, 1] at prediction time to keep only your real classes.*（出处：Usage Examples）
   - 「classes parameter（Parameter）」→「标签为空」：*Pass `classes=[0, 1]` at prediction time to keep only your real classes.*（出处：Usage Examples）

补充说明：我另外查了「结果」这个节点，在 CAUSES / SOLVES / REQUIRES 这几类关系下没有边，所以关于「结果」本身没有可引用的原文。
```

## B2

**问**：报 TypeError: SimpleTokenizer object is not callable，怎么修？

**工具调用**：3 次

```
find_entity({"query": "TypeError: SimpleTokenizer object is not callable"})
find_entity({"query": "SimpleTokenizer"})
neighbors_of({"name": "SimpleTokenizer 类型错误", "query": "报 TypeError: SimpleTokenizer object i)
```

**答**：

```
**结论：** 这个 `TypeError: SimpleTokenizer object is not callable` 是 **clip 包装错了**导致的；修法是安装正确的 `clip` 包。

**依据（原文）：**

1. **原因** — `[CAUSES] <- clip 包错误`：If you get the above error during prediction, it means you have the incorrect clip package installed.（出处：Installation）
2. **修法** — `[SOLVES] <- ultralytics CLIP 包`：Install the correct clip package by running the following（出处：Installation）
3. **修法** — `[SOLVES] <- 正确的 clip 包`：Install the correct `clip` package by running the following（出处：Installation）

补充说明：图上只给出了「装正确的 clip 包」这一条修复路径，具体要执行的安装命令原文里写的是 "running the following"，但命令本身没有出现在返回的原文中，所以这里不替你补写命令。
```

## B3

**问**：YOLO12 有哪几条已知问题？

**工具调用**：2 次

```
find_entity({"query": "YOLO12 已知问题"})
neighbors_of({"name": "YOLO12", "rels": "CAUSES,SOLVES", "query": "YOLO12 有哪几条已知问题？"})
```

**答**：

```
YOLO12 在图上有 5 条已知问题（都挂在 CAUSES 关系下，指向 Pitfall 节点）：

1. **训练不稳定**：YOLO12 remains a community-driven release that may exhibit training instability（出处：Overview）
2. **CPU 吞吐量较低**：slower CPU throughput due to its heavy attention blocks（出处：Overview）
3. **显存占用升高**：elevated memory consumption, and slower CPU throughput due to its heavy attention blocks（出处：Overview）
4. **模型权重缺失**：no pretrained `.pt` files are currently available for them（出处：Supported Tasks and Modes）
5. **分割、姿态、分类和 OBB 无预训练权重**：no pretrained .pt files are currently available for them（出处：Supported Tasks and Modes）

其中第 2、3 条同源于「heavy attention blocks」这一原因；第 4、5 条是同一句原文在图上拆成的两个节点，实质是同一件事：这些任务目前没有可用的预训练 `.pt` 权重。
```

## B4

**问**：RT-DETR 的 num_queries 调小会怎样？

**工具调用**：4 次

```
find_entity({"query": "RT-DETR 的 num_queries 调小会怎样？"})
find_entity({"query": "num_queries"})
neighbors_of({"name": "num_queries", "query": "RT-DETR 的 num_queries 调小会怎样？", "rels": "CAUSES)
path_between({"a": "num_queries", "b": "RT-DETR"})
```

**答**：

```
**结论：把 RT-DETR 的 num_queries 调小，会拉低 mAP，需要在你的数据集上验证这个取舍。**

依据（原文）：

1. num_queries 是 RT-DETR 的一个参数，默认值为 300，文档把它描述为「Reduce object queries (default: 300)」——出处：Usage Examples（关系：RT-DETR -[HAS_PARAM]-> num_queries）。
2. 调小它会带来 mAP 下降的后果：「Both settings can lower mAP — validate the trade-off on your dataset before deployment.」——出处：Usage Examples（关系：num_queries -[CAUSES]-> mAP 偏低（Pitfall））。

补充说明：原文用的是「Both settings」，说明这个 mAP 下降的坑是两种设置共有的；图上 num_queries 只连出这两条边，没有更细的数值影响（比如具体掉多少点、查询数下限）的说明。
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
**结论：** 图上没有「一句 init 就跑」这个节点，但 SAM 3 确实不能像其他 Ultralytics 模型那样开箱即用——它需要先手动申请并下载权重，而且推理走的是 predict 模式（视频还要用专门的 predictor）。

**依据：**

1. 权重不会自动下载（这是它与其他模型最大的差别）：
   - 「Unlike other Ultralytics models, SAM 3 weights (sam3.pt) are not automatically downloaded.」（REQUIRES → 手动下载权重，出处：Installation）
   - 「SAM 3 weights (`sam3.pt`) are **not automatically downloaded**.」（CAUSES → 手动下载权重，出处：Installation）

2. 权重还得先申请访问权限：
   - 「You must first request access for the model weights」（REQUIRES → 模型权重，出处：Installation）

3. 运行方式不是简单 init，而是走 predict 模式：
   - 「In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.」（REQUIRES → 推理（Mode），出处：Overview）

4. 附带的其他限制（不是 init 问题的直接原因，但属于使用门槛）：
   - 「Larger and slower than specialized detection models like YOLO」（CAUSES → 算力需求高，出处：Limitations）
   - 「compositional reasoning is limited without MLLM assistance」（CAUSES → 组合推理能力有限，出处：Limitations）

图里没有关于「init 一行代码」的具体说明，所以「不能一句 init」的直接机制只能落到上面第 1、2、3 条：权重需申请+手动下载，且推理需走 predict 模式。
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
**结论：这是视觉提示（框/点）本身的设计行为，并非 bug。** 给框或点这类视觉提示时，模型只会分割该位置上的那一个特定物体，效果和 SAM 2 一样。

依据：

1. **视觉提示 → 仅分割指定目标（CAUSES）**：「will segment only the specific object at that location, just like SAM 2」（出处：How to Use SAM 3: Versatility in Concept Segmentation）

2. **想分割某个概念的全部实例，要换预测器（SOLVES）**：「To segment all instances of a concept, use SAM3SemanticPredictor with text or exemplar prompts as shown above.」（出处：How to Use SAM 3: Versatility in Concept Segmentation）

也就是说，如果你希望分割出所有同类物体，就不应使用框/点这类视觉提示，而应改用 `SAM3SemanticPredictor`，并配合文本提示或示例（exemplar）提示。
```

**合计工具调用 41 次**
