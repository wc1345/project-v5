# 对照：检索层 vs agent（A 套）

同一批 12 道题，两条路各答一遍。**判分栏留空——对错得人来判。**

| | 检索层 `ask_rules` | agent `agent_kg` |
|---|---|---|
| 做什么 | 认实体 → 按问法挑关系 → 列边 | 模型决定查谁、查几次，再组织成句 |
| 模型调用 | 0 | 每题 2~4 次 |
| 产出 | 边 + 原文 | 一段话 + 引用 |

## A1　SAM 3 能做哪几类分割和跟踪任务？

**检索层**（认出：SAM 3｜name｜6 条边）

```
节点：SAM 3（Model）
[SUPPORTS] -> 可提示概念分割（Task）：For Promptable Concept Segmentation with text and image exemplar prompts, see SAM 3.　｜　出处：SAM 2: Segment Anything Model 2 | Ultralytics
[SUPPORTS] -> 可提示视觉分割（Task）：SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks　｜　出处：How to Use SAM 3: Versatility in Concept Segmentation
[SUPPORTS] -> 单目标分割（Task）：SAM 3 maintains full backward compatibility with SAM 2's visual prompting for single-object segmentation　｜　出处：How to Use SAM 3: Versatility in Concept Segmentation
[SUPPORTS] -> 可提示分割（Task）：Pick a specialized family only when you need promptable segmentation (SAM 3)　｜　出处：Featured Models
[SUPPORTS] -> 推理（Mode）：In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.　｜　出处：Overview
[SUPPORTS] -> 视频跟踪（Task）：native support for concept segmentation with text prompts
```

**agent**（2 次工具｜焦点：SAM 3）

```
**结论：SAM 3 覆盖两类可提示分割任务（PCS 与 PVS），并支持视频跟踪；单目标分割保持与 SAM 2 的向后兼容。**

具体任务清单：

1. **可提示概念分割（Promptable Concept Segmentation, PCS）** —— 支持文本提示和图像示例提示。
   - 「For Promptable Concept Segmentation with text and image exemplar prompts, see SAM 3.」（SAM 2: Segment Anything Model 2 | Ultralytics）
   - 「SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks」（How to Use SAM 3: Versatility in Concept Segmentation）

2. **可提示视觉分割（Promptable Visual Segmentation, PVS）** —— 与 PCS 并列支持。
   - 「SAM 3 supports both Promptable Concept Segmentation (PCS) and Promptable Visual Segmentation (PVS) tasks」（How to Use SAM 3: Versatility in Concept Segmentation）

3. **单目标分割** —— 完整保留 SAM 2 的视觉提示能力。
   - 「SAM 3 maintains full backward compatibility with SAM 2's visual prompting for single-object segmentation」（How to Use SAM 3: Versatility in Concept Segmentation）

4. **视频跟踪** —— 原生支持文本提示、图像示例提示的概念分割，以及视频跟踪。
   - 「native support for concept segmentation with text prompts, image exemplar prompts, and video tracking」（SAM 3: Segment Anything with Concepts | Ultralytics）

5. **运行方式** —— 在 Ultralytics 中通过 predict 模式运行，跟踪走专门的 video predictors。
   - 「In Ultralytics, SAM 3 r
```

调用路径：find_entity({"query": "SAM 3 能做哪几类分割和跟踪任务？"}) → neighbors_of({"name": "SAM 3", "rels": "SUPPORTS", "query": "SAM 3 能做哪几类分割和跟踪任务？"})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## A2　SAM 2 靠什么把前面的帧带到后面的帧？

**检索层**（认出：SAM 2｜name｜4 条边）

```
节点：SAM 2（Model）
[USES] <- auto_annotate（Concept）：Auto-annotation pairs SAM 2 with a pretrained detection model to generate segmentation datasets quickly　｜　出处：Auto-Annotation: Efficient Dataset Creation
[USES] -> 零样本泛化（Concept）：SAM 2 can segment objects it has never encountered before, demonstrating strong zero-shot generalization.　｜　出处：Key Features
[USES] -> 记忆机制（Concept）：It uses a memory mechanism to keep track of objects across frames　｜　出处：Key Features
[USES] -> 基于提示的接口（Concept）：It uses a flexible prompt-based interface　｜　出处：Key Features
```

**agent**（3 次工具｜焦点：记忆机制）

```
**结论：SAM 2 靠「记忆机制」（memory mechanism）把前面的帧带到后面的帧。** 该机制由三部分组成：memory encoder（记忆编码器）、memory bank（记忆库）和 memory attention module（记忆注意力模块）。

依据：
1. 「It uses a memory mechanism to keep track of objects across frames」——出处：Key Features（SAM 2 → USES → 记忆机制）
2. 「Includes a memory encoder, memory bank, and memory attention module」——出处：Model Architecture（记忆机制 → PART_OF → SAM 2）

补充：SAM 2 在 Ultralytics 中通过 `SAM2DynamicInteractivePredictor` 使用（「The SAM2DynamicInteractivePredictor is designed to work with SAM 2 models」，出处：Dynamic Interactive Segment and Track）；它也可以与预训练检测模型配合，用于自动标注（「Auto-annotation pairs SAM 2 with a pretrained detection model to generate segmentation datasets quickly」，出处：Auto-Annotation: Efficient Dataset Creation）。
```

调用路径：find_entity({"query": "SAM 2 靠什么把前面的帧带到后面的帧？"}) → neighbors_of({"name": "SAM 2", "query": "SAM 2 靠什么把前面的帧带到后面的帧？", "rels": "USES,REQUIRES,SOLVE) → neighbors_of({"name": "记忆机制", "query": "SAM 2 靠什么把前面的帧带到后面的帧？"})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## A3　YOLOE 做开放词汇检测，底层靠什么？

**检索层**（认出：YOLOE｜name｜8 条边）

```
节点：YOLOE（Model）
[USES] -> YOLOEPESegTrainer（Concept）：YOLOEPESegTrainer fuses your class names into the head and fine-tunes from there　｜　出处：Usage Examples
[USES] -> YOLO26（Model）：Built on the Ultralytics YOLO architectures — YOLOv8, YOLO11 and YOLO26　｜　出处：YOLOE Open-Vocabulary Detection & Segmentation | Ultralytics
[USES] -> 掩码分支（Concept）：Instance segmentation comes from a mask branch on the detection head, as in YOLOv8-Seg　｜　出处：Architecture Overview
[USES] -> SAVPE（Concept）：encodes semantic and activation features from an example box, conditioning the model on objects that look like it　｜　出处：Architecture Overview
[USES] -> 文本提示（Concept）：which takes the classes as a text prompt, a visual example, or a built-in vocabulary　｜　出处：Models
[USES] -> RepRTA（Concept）：refines text embeddings from CLIP through a small auxiliary network　｜　出处：Architecture Overview
[USES] -> LRPC（Concept）：Lazy Region-Pr
```

**agent**（3 次工具｜焦点：开放词汇检测）

```
**结论：YOLOE 的开放词汇能力建立在三个组件上——RepRTA（文本侧）、SAVPE（视觉示例侧）、LRPC（区域-词表匹配），并挂在 YOLO 检测架构（YOLOv8 / YOLO11 / YOLO26 骨干 + 无锚框解耦头）之上。**

依据（均来自图上的边，出处为原文小节）：

1. **RepRTA** —— 用一个小辅助网络精炼 CLIP 出来的文本嵌入：
   「refines text embeddings from CLIP through a small auxiliary network」｜出处：Architecture Overview
2. **SAVPE** —— 从示例框里编码语义与激活特征，让模型以「长得像它的物体」为条件：
   「encodes semantic and activation features from an example box, conditioning the model on objects that look like it」｜出处：Architecture Overview
3. **LRPC** —— 把区域嵌入与内置的 4,585 个名称词表做匹配：
   「Lazy Region-Prompt Contrast (LRPC) matches region embeddings against a built-in 4,585-name vocabulary」｜出处：Architecture Overview
4. **提示形式** —— 类别可以走文本提示、视觉示例或内置词表三种入口：
   「which takes the classes as a text prompt, a visual example, or a built-in vocabulary」｜出处：Models
5. **底层检测架构** —— 建在 Ultralytics YOLO 架构上（YOLOv8、YOLO11、YOLO26），带多尺度融合 neck 和无锚框解耦头：
   「Built on the Ultralytics YOLO architectures — YOLOv8, YOLO11 and YOLO26」｜出处：YOLOE Open-Vocabulary Detection & Segmentation | Ultralytics
   「a neck for multi-scale fusion, and an anchor-free, decoupled head predicting classes and boxes」｜出处：Architecture Overview
6. **分割分支** —— 实例分割来自检测头上的 mask 分支，与 YOLOv8-Seg 同思路：
   「
```

调用路径：find_entity({"query": "YOLOE 做开放词汇检测，底层靠什么？"}) → neighbors_of({"name": "YOLOE", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "REQUIRES,USES,SUPPOR) → neighbors_of({"name": "开放词汇检测", "query": "YOLOE 做开放词汇检测，底层靠什么？", "rels": "REQUIRES,USES,SUPPO)

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## A4　跑 track 模式之前至少要有什么，默认能选哪些跟踪器？

**检索层**（认出：跟踪 ↔ 跟踪器｜alias｜11 条边）

```
跟踪 -[HAS_PARAM]-> 跟踪器　｜　原文：Swap to another tracker by changing the tracker argument.　｜　出处：Quick Start
跟踪 -[USES]-> 跟踪器　｜　原文：the tracker is created at inference time by model.track()　｜　出处：FAQ
节点：跟踪（）
节点：跟踪器（）
[REQUIRES] -> 推理（Mode）：it runs on top of predict for Detect, Segment, Pose and OBB models　｜　出处：Featured Models
[SUPPORTS] <- YOLOE（Model）：Every checkpoint below is an instance segmentation model and supports val, predict, export and track.　｜　出处：Available Models
[SUPPORTS] <- YOLO27（Model）：YOLO27 Detect, Segment, Pose, and OBB models will also work with Track mode　｜　出处：Supported Tasks and Modes
[REQUIRES] -> 训练好的模型（Concept）：To run the tracker on video streams, use a trained Detect, Segment, Pose, or OBB model　｜　出处：Quick Start
[REQUIRES] -> 视频预测器（Concept）：SAM 2 and SAM 3 track through their own video predictors　｜　出处：Featured Models
[REQUIRES] -> 跟踪器 YAML（Concept）：Enable one by passing 
```

**agent**（3 次工具｜焦点：跟踪器）

```
**结论**

跑 track 模式之前，至少要有两样东西：
1. **一个训练好的模型**（Detect / Segment / Pose / OBB 之一，例如 YOLO26n）；
2. **一个跟踪器 YAML 配置文件**——通过 `tracker` 参数传进去启用。

默认能选的跟踪器共 **6 个**：**TrackTrack（默认）**、BoT-SORT、ByteTrack、OC-SORT、Deep OC-SORT、FastTracker。

**依据**

- 前提 · 模型：「To run the tracker on video streams, use a trained Detect, Segment, Pose, or OBB model」｜出处：Quick Start
- 前提 · 模型（具体型号）：「use a trained Detect, Segment, Pose, or OBB model such as YOLO26n」｜出处：Quick Start
- 前提 · 配置文件：「Enable one by passing its YAML config file to the `tracker` argument.」｜出处：Supported Trackers
- 跟踪器清单与默认项：「It includes six trackers: TrackTrack (default), BoT-SORT, ByteTrack, OC-SORT, Deep OC-SORT, and FastTracker.」｜出处：Track
- 默认跟踪器用法：「Run tracking on a video with the default TrackTrack tracker.」｜出处：Quick Start
- 内置数量：「Ultralytics YOLO ships with six built-in trackers.」｜出处：Supported Trackers
- 跟踪器在推理时创建：「the tracker is created at inference time by model.track()」｜出处：FAQ
- 自定义跟踪器：`results = model.track(source="https://youtu.be/LNwODJXcvt4", tracker="custom_tracker.yaml")`（即除内置 6 个外也可传自定义 YAML）

**补充两点（同一批原文里带出的）**

- track 模式建立在 predict 之上：「it runs on top of predict for Detect, Segment, Pose and OBB models」｜出处：Featured Models
-
```

调用路径：find_entity({"query": "跑 track 模式之前至少要有什么，默认能选哪些跟踪器？"}) → neighbors_of({"name": "跟踪", "rels": "REQUIRES,USES", "query": "跑 track 模式之前至少要有什么，默认能选哪些跟踪器？") → neighbors_of({"name": "跟踪器", "rels": "USES,REQUIRES,PART_OF", "query": "默认能选哪些跟踪器？"})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## A5　benchmark 模式量的是哪些指标、在什么格式上比？

**检索层**（认出：基准测试｜alias｜15 条边）

```
节点：基准测试（Mode）
[USES] -> 导出格式（Concept）：Benchmark mode is used to profile the speed and accuracy of various export formats for YOLO.　｜　出处：Benchmark
[SUPPORTS] <- YOLO26（Model）：from training and validation to prediction, export, tracking, and benchmarking　｜　出处：Introduction
[USES] <- YOLO26（Model）：Benchmark mode in Ultralytics YOLO26 measures the speed and accuracy of your model across a range of export formats　｜　出处：Introduction
[HAS_PARAM] -> imgsz（Parameter）：Benchmark mode uses the same square image size across PyTorch and exported formats for fair comparison.　｜　出处：FAQ
[SUPPORTS] <- YOLOv8（Model）：YOLOv8 models can be benchmarked for speed and accuracy across export formats such as PyTorch, ONNX, and TensorRT.　｜　出处：FAQ
[USES] -> ONNX（Concept）：Benchmark mode in Ultralytics YOLO26 is used to analyze the speed and accuracy of various export formats　｜　出处：FAQ
[HAS_PARAM] -> quantize（Parameter）：A
```

**agent**（4 次工具｜焦点：基准测试）

```
## 结论

**量三类东西：导出格式的体积、任务指标（精度）、以及每张图的推理时间（毫秒）。**

**指标（按任务分）：**
- 检测、分割、姿态、OBB：`mAP50-95`
- 语义分割：`mIoU`
- 深度估计：`δ1`
- 分类：`accuracy_top1`
- 另外还有：导出格式的**模型大小（size）**、**每张图推理时间（ms/image）**

**在什么格式上比：** 各种导出格式之间横向比，文档点名的有 **ONNX、OpenVINO、TensorRT** 等（"and others"）。

## 依据

1. 「Benchmark mode is used to profile the speed and accuracy of various export formats for YOLO. The benchmarks provide information on the size of the exported format, its task metric (mAP50-95 for detection, segmentation, pose and OBB, `mIoU` for semantic segmentation, δ1 for depth estimation, or `accuracy_top1` for classification), and the inference time in milliseconds per image across various export formats like ONNX, OpenVINO, TensorRT and others.」——usage__python · Benchmark

2. 「Benchmark mode profiles the speed and accuracy of various export formats for YOLO26. This mode provides comprehensive metrics on model size, accuracy (mAP50-95 for detection, segmentation, pose, and OBB; mIoU for semantic segmentation; δ1 for depth; or accuracy_top1 for classification), and inference time across different formats like ONNX, OpenVINO, and TensorRT.」——modes · Benchmark

3. 图上边：[USES] 基准测试 → 导出格式：「Benchmark mode is used 
```

调用路径：find_entity({"query": "benchmark 模式量的是哪些指标、在什么格式上比？"}) → neighbors_of({"name": "基准测试", "query": "benchmark 模式量的是哪些指标、在什么格式上比？"}) → neighbors_of({"name": "基准测试", "query": "benchmark 模式量的是哪些指标、在什么格式上比？", "rels": "USES,REQUIRES) → search_docs({"query": "benchmark 模式量的是哪些指标、在什么格式上比？", "k": 4})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## A6　YOLO-NAS 为什么不再更新？用它得装什么？

**检索层**（认出：YOLO-NAS｜name｜5 条边）

```
节点：YOLO-NAS（Model）
[REQUIRES] -> super-gradients（Concept）：YOLO-NAS models need the super-gradients package, which requires a Python 3.10 environment　｜　出处：Usage Examples
[CAUSES] -> 原团队不再更新（Pitfall）：Ultralytics continues to support their use, but no further updates from the original team are expected.　｜　出处：YOLO-NAS Object Detection | Ultralytics
[CAUSES] -> 无活跃维护（Pitfall）：these models are no longer actively maintained by Deci　｜　出处：YOLO-NAS Object Detection | Ultralytics
[REQUIRES] -> Python 3.10（Concept）：which requires a Python 3.10 environment　｜　出处：Usage Examples
[CAUSES] -> 不支持训练（Pitfall）：the `ultralytics` package does not support training it　｜　出处：Usage Examples
```

**agent**（2 次工具｜焦点：YOLO-NAS）

```
**结论**

1. **不再更新的原因**：YOLO-NAS 的原团队（Deci）已停止维护，Ultralytics 仍支持使用这些模型，但不再期待原团队提供更新。
2. **使用它需要安装**：`super-gradients` 包，并且需要 Python 3.10 环境。
3. **额外限制**：`ultralytics` 包不支持训练 YOLO-NAS。

**依据**

- 「YOLO-NAS models need the super-gradients package, which requires a Python 3.10 environment」——出处：Usage Examples
- 「Ultralytics continues to support their use, but no further updates from the original team are expected.」——出处：YOLO-NAS Object Detection | Ultralytics
- 「these models are no longer actively maintained by Deci」——出处：YOLO-NAS Object Detection | Ultralytics
- 「which requires a Python 3.10 environment」——出处：Usage Examples
- 「the `ultralytics` package does not support training it」——出处：Usage Examples
```

调用路径：find_entity({"query": "YOLO-NAS 为什么不再更新？用它得装什么？"}) → neighbors_of({"name": "YOLO-NAS", "rels": "CAUSES,REQUIRES,SOLVES", "query": "YOLO-NAS 为什么不再更)

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B1　检测结果出来标签是空的，是怎么回事？

**检索层**（认出：检测结果标签为空｜table｜3 条边）

```
节点：检测结果标签为空（Pitfall）
[SOLVES] <- classes（Parameter）：Pass classes=[0, 1] at prediction time to keep only your real classes.　｜　出处：Usage Examples
[CAUSES] <- 空字符串背景类别（Concept）：so its detections come back with an empty label　｜　出处：Usage Examples
[SOLVES] <- classes parameter（Parameter）：Pass `classes=[0, 1]` at prediction time to keep only your real classes.　｜　出处：Usage Examples
```

**agent**（6 次工具｜焦点：空字符串背景类别）

```
## 结论

检测结果标签为空，最可能的原因是：**你用的是 prompt-free（无提示）的 YOLOE 检查点，它带有一个空字符串的背景类别，因此该类别下的检测结果返回时标签就是空的。**

## 依据

1. **直接原因**：图上的边 `空字符串背景类别 —CAUSES→ 检测结果标签为空`
   > "so its detections come back with an empty label"　｜　出处：Usage Examples

2. **怎么解决**：在预测时用 `classes` 参数过滤掉背景类，只保留你真正的类别
   > "Pass `classes=[0, 1]` at prediction time to keep only your real classes."　｜　出处：Usage Examples（`classes` 参数 / `classes parameter` 两条 SOLVES 边）

3. **相关背景**（文档原文，models__yoloe · YOLOE Performance on LVIS）：
   > "The prompt-free checkpoints answer from their built-in vocabulary with no prompt supplied."

   也就是说，prompt-free 检查点靠内置词表作答，词表里包含背景项，所以会出现空标签。

## 补充说明

- 如果你看到的不是「空标签」而是 `object0`、`object1` 这类名字，那是另一个问题（FAQ 里有专门条目 "Why are my detections labeled object0 and object1 instead of my class names?"），文档建议改用同尺度的 `*-seg-pf.pt` 文件来获得内置词表，而不是你自己的类名：
  > "Load the `*-seg-pf.pt` file of the same scale instead when you want the built-in vocabulary rather than your own class names."　｜　出处：models__yoloe · FAQ

- 图里只覆盖了「空字符串背景类别 → 标签为空」这一条因果边和 `classes` 过滤这一条解法边；具体 `classes=[...]` 的索引怎么对应你的类别顺序，属于操作细节，图上没有，需要去 Usage Examples 原文核对。
```

调用路径：find_entity({"query": "检测结果出来标签是空的，是怎么回事？"}) → search_docs({"query": "检测结果出来标签是空的，是怎么回事？"}) → neighbors_of({"name": "检测结果标签为空", "query": "检测结果出来标签是空的，是怎么回事？", "rels": "CAUSES,SOLVES,REQUI) → search_docs({"query": "Why are my detections labeled object0 and object1 instead of my class) → neighbors_of({"name": "空字符串背景类别", "query": "检测结果出来标签是空的，是怎么回事？"}) → search_docs({"k": 4, "query": "empty label background class prompt-free vocabulary detection)

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B2　报 TypeError: SimpleTokenizer object is not callable，怎么修？

**检索层**（认出：SimpleTokenizer 类型错误｜table｜3 条边）

```
节点：SimpleTokenizer 类型错误（Pitfall）
[CAUSES] <- clip 包错误（Concept）：If you get the above error during prediction, it means you have the incorrect clip package installed.　｜　出处：Installation
[SOLVES] <- ultralytics CLIP 包（Concept）：Install the correct clip package by running the following　｜　出处：Installation
[SOLVES] <- 正确的 clip 包（Concept）：Install the correct `clip` package by running the following　｜　出处：Installation
```

**agent**（4 次工具｜焦点：SimpleTokenizer 类型错误）

```
**结论：这个报错的原因是装错了 `clip` 包，并非代码问题。** 换成正确的 `clip` 包即可。

依据：

1. **报错原因**：`SimpleTokenizer object is not callable` 这个错误在预测时出现，说明你安装的 `clip` 包不正确。
   > "If you get the above error during prediction, it means you have the incorrect clip package installed." — Installation

2. **修复方式**：安装正确的 `clip` 包。
   > "Install the correct `clip` package by running the following" — Installation
   > "Install the correct clip package by running the following" — Installation

3. **相关背景**：Ultralytics 的文本提示功能依赖 `ultralytics/CLIP`，它提供 tokenizer；首次调用 `set_classes()` 时会从 GitHub 用 pip 安装。
   > "The first `set_classes()` call installs [ultralytics/CLIP](https://github.com/ultralytics/CLIP) from GitHub with `pip` (it provides the tokenizer) and downloads a TorchScript text encoder **into the current working directory**." — models__yoloe · Installation and Requirements

补充说明：知识图谱中只记录了「装错 clip 包会导致该错误」和「安装正确的 clip 包可以解决」这两条关系，**具体的安装命令原文没有在检索到的段落里给出**（文档中写的是 "run the following"，但代码块未被检索到）。建议直接查看 Installation 页面对应小节，获取确切的 pip 命令；通常做法是先卸载错误的 `clip` 包，再安装 `ultralytics/CLIP`。
```

调用路径：find_entity({"query": "报 TypeError: SimpleTokenizer object is not callable，怎么修？"}) → search_docs({"query": "报 TypeError: SimpleTokenizer object is not callable，怎么修？"}) → neighbors_of({"name": "SimpleTokenizer 类型错误", "query": "报 TypeError: SimpleTokenizer object i) → search_docs({"query": "SimpleTokenizer object is not callable incorrect clip package install)

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B3　YOLO12 有哪几条已知问题？

**检索层**（认出：YOLO12｜name｜11 条边）

```
节点：YOLO12（Model）
[COMPARES_WITH] -> RT-DETR（Model）：YOLO12s offers a +1.5% mAP improvement and a +42% speed increase　｜　出处：FAQ
[COMPARES_WITH] -> YOLO11（Model）：YOLO12 improves accuracy at all model scales compared to prior YOLO models like YOLOv10 and YOLO11　｜　出处：FAQ
[CAUSES] -> 训练不稳定（Pitfall）：YOLO12 remains a community-driven release that may exhibit training instability　｜　出处：Overview
[CAUSES] -> CPU 吞吐量较低（Pitfall）：slower CPU throughput due to its heavy attention blocks　｜　出处：Overview
[CAUSES] -> 显存占用升高（Pitfall）：elevated memory consumption, and slower CPU throughput due to its heavy attention blocks　｜　出处：Overview
[USES] -> FlashAttention（Concept）：Using FlashAttention to minimize memory access overhead　｜　出处：Key Features
[CAUSES] -> 任务权重缺失（Pitfall）：no pretrained .pt files are currently available for them　｜　出处：Supported Tasks and Modes
[REQUIRES] -> 从 YAML 配置训练（Concept）：those variants support
```

**agent**（2 次工具｜焦点：YOLO12）

```
**结论：YOLO12 在图上共有 4 条已知问题（CAUSES 边），全部来自官方文档的 Overview 与 Supported Tasks and Modes 两节。**

1. **训练不稳定** — YOLO12 remains a community-driven release that may exhibit training instability（出处：Overview）
2. **CPU 吞吐量较低** — slower CPU throughput due to its heavy attention blocks（出处：Overview）
3. **显存占用升高** — elevated memory consumption, and slower CPU throughput due to its heavy attention blocks（出处：Overview）
4. **任务权重缺失** — no pretrained .pt files are currently available for them（出处：Supported Tasks and Modes）

补充说明：第 2、3 条同源于「heavy attention blocks」这一原因，文档原文把显存升高和 CPU 变慢写在同一句里；第 4 条指的是部分任务没有可用的预训练 `.pt` 权重。
```

调用路径：find_entity({"query": "YOLO12 有哪几条已知问题？"}) → neighbors_of({"name": "YOLO12", "rels": "CAUSES", "query": "YOLO12 有哪几条已知问题？"})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B4　RT-DETR 的 num_queries 调小会怎样？

**检索层**（认出：num_queries｜name｜1 条边）

```
节点：num_queries（Parameter）
[HAS_PARAM] <- RT-DETR（Model）：Reduce object queries (default: 300)　｜　出处：Usage Examples
```

**agent**（5 次工具｜焦点：num_queries）

```
**结论：把 RT-DETR 的 `num_queries` 调小，可以降低推理延迟，但 mAP 会下降；下降幅度取决于数据集里每张图的目标数量。**

具体依据：

1. **`num_queries` 是 RT-DETR 的推理期参数，默认值为 300，调小它不需要重新训练。**
   > RT-DETR pretrained weights support two inference-time settings to reduce latency without retraining: … **`num_queries`**: Reduce object queries (default: 300).
   > —— models__rtdetr · Usage Examples

2. **调小后的实测效果：在 COCO 上降到 100，延迟从 8.0 ms 降到 7.4 ms，mAP 从 52.7 降到 51.7。**
   > Lowering to 100 can reach 7.4 ms / 51.7 mAP on COCO in the same setup.
   > —— models__rtdetr · Usage Examples

3. **mAP 下降的幅度与每张图的目标数量有关：目标越少，下降越小；但需要验证权衡。**
   > On datasets with fewer objects per image the mAP drop is typically smaller, but keep the val… / Both settings can lower mAP — validate the trade-off on your dataset before deployment.
   > —— models__rtdetr · Usage Examples（图上 `num_queries -[CAUSES]-> mAP 偏低` 这条边也指向同一段原文）

4. **补充：`num_queries` 与 `max_det` 不是一回事。`max_det` 只限制推理后返回的预测数量，无法让 RT-DETR 返回超过 300 个检测结果。**
   > For RT-DETR, `max_det` caps how many predictions are returned after inference…
   > —— models__rtdetr · FAQ

另外，同一段原文还提到另一个降低延迟的推理期参数 `eval_idx`（提前停止解码，例如 `eval_idx=3` 只用 4 层，T4 + TensorRT v10.11 上 RT-DETR-L 从 8.0 ms / 52.7 mAP 变为 7.4 ms
```

调用路径：find_entity({"query": "RT-DETR 的 num_queries 调小会怎样？"}) → find_entity({"query": "num_queries"}) → neighbors_of({"name": "num_queries", "rels": "HAS_PARAM,CAUSES,REQUIRES,SOLVES", "query": "RT) → path_between({"a": "RT-DETR", "b": "num_queries"}) → search_docs({"query": "RT-DETR num_queries 调小会怎样？", "k": 4})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B5　SAM 3 为什么不能像普通模型那样一句 init 就跑？

**检索层**（认出：SAM 3｜name｜6 条边）

```
节点：SAM 3（Model）
[REQUIRES] -> 推理（Mode）：In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking.　｜　出处：Overview
[CAUSES] -> 手动下载权重（Concept）：SAM 3 weights (`sam3.pt`) are **not automatically downloaded**.　｜　出处：Installation
[REQUIRES] -> 手动下载权重（Concept）：Unlike other Ultralytics models, SAM 3 weights (sam3.pt) are not automatically downloaded.　｜　出处：Installation
[CAUSES] -> 组合推理能力有限（Pitfall）：compositional reasoning is limited without MLLM assistance　｜　出处：Limitations
[REQUIRES] -> 模型权重（Concept）：You must first request access for the model weights　｜　出处：Installation
[CAUSES] -> 算力需求高（Pitfall）：Larger and slower than specialized detection models like YOLO　｜　出处：Limitations
```

**agent**（3 次工具｜焦点：SAM 3）

```
**结论：SAM 3 不能像普通模型那样一句 `init` 就跑，核心原因是权重不会自动下载，必须先申请访问权限、手动下载 `sam3.pt` 并放到工作目录或指定完整路径。**

依据：

1. **权重不自动下载（这是直接原因）**
   > "Unlike other Ultralytics models, SAM 3 weights (`sam3.pt`) are **not automatically downloaded**. You must first request access for the model weights on the [SAM 3 model page on Hugging Face](https://huggingface.co/facebook/sam3) and then, once approved, download `sam3.pt` from that page. Place the downloaded `sam3.pt` file in your working directory or specify the full path when loading the model."
   —— models__sam-3 · Installation

2. **必须先申请访问权限（图上的 REQUIRES 边）**
   > "You must first request access for the model weights" —— Installation

3. **SAM 3.1 的权重同样受限**
   > "SAM 3.1 weights (`sam3.1_multiplex.pt`) are gated the same way on the [SAM ..." —— models__sam-3 · Installation

4. **运行方式本身是 predict 模式**（不是靠一句 init 就完事）
   > "In Ultralytics, SAM 3 runs through predict mode, with dedicated video predictors for tracking." —— Overview

补充：图上还挂着两条 SAM 3 的固有限制，虽然不直接解释「init 跑不起来」，但会影响使用预期：
- 算力需求高："Larger and slower than specialized detection models like YOLO" —— Limitations
- 组合推理能力有限："compositional reasoning is limited without MLLM assistance" —— Limitations

所以流
```

调用路径：find_entity({"query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？"}) → neighbors_of({"name": "SAM 3", "query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？", "rels": "REQUIRES,CA) → search_docs({"query": "SAM 3 为什么不能像普通模型那样一句 init 就跑？权重需要手动下载、申请访问", "k": 4})

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## B6　加了视觉提示（框/点）以后，为什么只分割到那一个物体？

**检索层**（认出：仅分割指定目标｜table｜2 条边）

```
节点：仅分割指定目标（Pitfall）
[CAUSES] <- 视觉提示（Concept）：will segment only the specific object at that location, just like SAM 2　｜　出处：How to Use SAM 3: Versatility in Concept Segmentation
[SOLVES] <- SAM3SemanticPredictor（Concept）：To segment all instances of a concept, use SAM3SemanticPredictor with text or exemplar prompts as shown above.　｜　出处：How to Use SAM 3: Versatility in Concept Segmentation
```

**agent**（4 次工具｜焦点：视觉提示）

```
**结论：这是 SAM 3 的预期行为，并非 bug。视觉提示（框或点）属于「指定实例」模式，模型只会分割你标注位置上的那一个物体，效果和 SAM 2 一样。要分割某个概念的所有实例，需要改用文本提示或示例提示，并配合 `SAM3SemanticPredictor`。**

依据：

1. **视觉提示只分割指定位置的那一个物体**
   「will segment only the specific object at that location, just like SAM 2」
   —— How to Use SAM 3: Versatility in Concept Segmentation

2. **想分割某个概念的全部实例，应改用语义预测器**
   「To segment all instances of a concept, use SAM3SemanticPredictor with text or exemplar prompts as shown above.」
   —— How to Use SAM 3: Versatility in Concept Segmentation

3. **附带提醒：视觉提示不携带你的类别标签**
   「Visual prompts do not carry your labels.」
   —— Choosing a Prompting Mode

4. **视觉提示里的 class ID 只用于把示例分组，模型输出的是 object0、object1 这类名字**
   「The class IDs in visual_prompts group examples together; the model reports them as object0, object1, and so on.」
   —— Choosing a Prompting Mode

5. **另外，视觉提示只有 Python API 支持，命令行不接受**
   「which only the Python API accepts」
   —— Usage Examples

所以，如果你想要「分割所有同类物体」，就不要用框或点，而应改用文本提示或示例提示，并配合 `SAM3SemanticPredictor`。
```

调用路径：find_entity({"query": "加了视觉提示（框/点）以后，为什么只分割到那一个物体？"}) → find_entity({"query": "视觉提示 框 点 分割"}) → neighbors_of({"name": "仅分割指定目标", "rels": "CAUSES,REQUIRES,SOLVES", "query": "加了视觉提示（框/点）以后，为什) → neighbors_of({"name": "视觉提示", "rels": "CAUSES,REQUIRES,USES", "query": "加了视觉提示（框/点）以后，为什么只分割到)

**判分**：检索层 ☐ 对 ☐ 部分 ☐ 错　　agent ☐ 对 ☐ 部分 ☐ 错

## 合计

- 题目 12 道
- agent 工具调用 41 次，平均 3.4 次/题
- 检索层 0 次模型调用
