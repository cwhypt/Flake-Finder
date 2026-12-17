# 手动显微镜工作流：当前行为参考

本文是 `flakeid.manual` 的现行说明，取代原先的 v2–v13 版本说明和开发方案（保留在 git 历史中）。日常上手见 [快速上手](manual-microscope-quickstart.md)，逐版变化见 [版本记录](manual-microscope-changelog.md)，待办与审查见 [后续开发](manual-microscope-next-steps.md)。

## 原则

- **只有显微镜操作流程（自动 → 手动）与原版不同。** 分析、评分、厚度和导出都复用原项目，参数本地化。原版模块默认行为不变；本地参数通过 `flakeid.rhombo.profile()` 之类的显式覆盖传入，不改全局常量。
- 移动、对焦、切换物镜和拍照由操作者完成；软件监听相机保存文件夹，导入、识别候选、记录地图、整理同一 flake 的多倍率照片。本机最高倍率 50×，不需要 100×。
- 不依赖载物台坐标。地图是图像像素坐标系中的相对位置；独立区域的原点不可比较。
- 原图永不删除或改写；导入时复制到项目旁的 `<项目名>_assets`。层数、面积等没有标定或验证时留空，并标注 `verified=false`。

## 模块分层

| 层 | 模块 | 说明 |
| --- | --- | --- |
| 核心（无 Tk） | `config`, `images`, `project`, `contrast`, `analysis`, `screening`, `detail`, `colourcal`, `review`, `objectives`, `localmap`, `acquisition`, `catalogue`, `resultexport` | 可无界面运行；`tests/test_manual_layering.py` 保证它们不导入 tkinter，也不导入可选功能 |
| 可选功能 | `batch`+`batchui`（批量重分析）、`merges`+`mergeui`（重复目标合并）、`demo`（合成演示）、`colourui`、`reviewui`、`catalogueui`、`calibrationui` | 都由主窗口按需导入；去掉其中任何一个不影响核心 |
| 界面 | `desktop` → `workbench` → `mapworkbench` → `workspace`（默认入口）、`guided`（逐步引导）、`gui` | 依赖 tkinter |

## 逐步引导（默认界面）

启动后默认隐藏完整工具区，点击 **开始／继续流程**，每次在同一个步骤窗口里做一个决定：说明当前该做什么（含需要手动完成的物理操作）、带默认选项、黄色边框标出唯一的主按钮。真实采集与合成演示共用同一流程（`guided.py`）：

1. 确认样品、材料、氧化层（默认 graphite / 285 nm，请按实际改）和探索倍率（默认 10×）。也可填样品备注（晶体/批次、剥离、其他；原版 Chip notes，导出 `<样品>_notes.json`）。
2. 默认打开 Moticam A5 实时画面，手动调 XYZ、确认实际物镜后，画面稳定约 1.2 秒自动抓拍，保留手动重拍；相机存图文件夹与已有照片导入是备用来源。
3. 低倍率下拍照；候选默认选中第一个供检查，**不会自动保留**，需明确点击保留。
4. 保持载物台不动，手动切到提示的物镜，点「我已切换到 …」（软件只同步倍率，不检测也不驱动物镜），再对焦拍照。
5. 并排比较低倍参考与新照片，明确确认归属或拒绝；没有新照片时停在等待步骤。（新照片到达时后台自动找它在低倍率照片上的视野：青框、是否盖住目标，只是提示；质量步骤里「记录视野位置」才写入空间链接，地图上画紫色框；`crossscale`）
6. 保留照片继续倍率清单；50× 可标记重拍，或打开并排复核。默认保留不等于接受分析结论或层数。
7. 拍完后手动切回探索物镜并确认，回到之前的低倍率照片、缩放和视野继续探索。
8. 「结束本轮」暂停接收，之后查看地图、导出，或明确跳过导出。

关闭引导同样暂停接收；再次点击「开始／继续流程」恢复。右上角 **完整工作台** 展开原有的采集、地图、照片、高级工具、结果库等。打开其他任务窗口时引导会让出并在其关闭后恢复，避免同时出现多个需要决策的窗口。后续界面修改遵守根目录 [AGENTS.md](../AGENTS.md)。

实时相机由 `camera.LiveCamera` 独立进程读取（Windows 使用 OpenCV DirectShow），Tk 只读取共享内存中的最新 BGR uint8 帧；等待驱动和断线不阻塞引导，取消时有界释放进程。`cameraui.CameraWindow` 是独立的连续取景步骤：明确确认物镜后，稳定约 1.2 秒自动抓拍，也可手动重拍；保存不带标注的原尺寸 PNG，冻结上下文并通过同一个 `FolderInbox → import_capture → analysis.analyze_record → Locator` 接口处理，结果仍交给原有 `capture` 回调。处理期间继续显示实时画面，返回引导时释放相机；更改视频尺寸后沿用按分辨率匹配的标定规则。

`liveposition` / `livenavui` 给实时画面加“我在地图哪里”：画面与地图里已拍的同倍率照片做只读匹配（与拼接同一算法，后台线程，不修改项目），右侧缩略地图显示当前取景框、目标（青色）和记录的原位（粉色），并给出目标在画面中心的左/右、上/下多少 px（有 µm/px 时同时给 µm）。方向是图片里的方向，不是载物台方向。引导的“原位切换物镜”一步可打开只对位的「实时居中」窗口，居中后记录视野中心（`return_live`），拍完 50× 回到 10× 时用同一窗口回到该位置；定位不上就显示丢失，不能记录。
`livefeedback` 用缩略图、固定锚点、灰度变化与相位相关检查画面是否稳定，防止缓慢累计移动被当成静止；这只用于抓拍与隐藏过期标记，不写入地图位置。同一视野只自动尝试一次。边框只有在原图保存、分析和 `Locator` 返回可靠结果后才变绿（首帧明确标为地图起点）；未处理、失败、配准冲突、无可靠重叠或当前画面已变化都保持红色。发现候选则停留为黄色，实时方框只在画面仍与抓拍视野一致时显示；用户明确跳过后才能继续自动前进。高倍率照片始终返回原有归属复核，自动抓拍不会接受质量或层数结论。低纹理或过暗时不自动抓拍；标注与中心十字只用于显示，不写入原图。详细操作见快速上手。

采集与分析失败分开处理：可解码的照片即使分析失败也保留到项目，记录 `capture_analysis_error`，不产生候选或自动定位。界面提示检查照明/对焦并重拍，重新分析成功后清除错误；损坏、未写完或发生 IO 错误的来源仍沿用文件队列重试。相机信息记录请求/驱动报告的格式以及连接时读取的曝光/白平衡属性，不把驱动属性当成物理曝光或颜色标定。

## 工作流程

1. 新建项目，填写样品分组、材料（graphite）和氧化层厚度，保存各物镜的实测 µm/px。
2. 探索倍率（5×/10×）下拍照；新照片自动导入并识别候选，同分组/物镜/尺寸的照片自动加入局部地图。
3. 保留有价值的候选（稳定 ID），在当前位置手动切到所需物镜拍照（默认 `10x,50x`，可设计划倍率）；照片归属确认与空间配准分别保存。
4. 拍完后回到探索倍率继续。在 Flake 结果库中整理、复核、导出。

## 识别与分析

- **统一入口** `analysis.analyze_record`：10× 且已设样品材料/氧化层并有像素尺寸 → 原版 rhombo 筛选（`find_flakes(rhombo=…)` + `rhombo.select`，`screening.py`）；50× → 原版高倍率分析（`hundred.analyse`、`screen100.features`、`clean_score`，`detail.py`）；其他情况退回对比度色块候选，并给出原因。
- **rhombo 本地化**：`screening.applied(profile)` 在当前线程里启用本机颜色路径、容差、层数窗口（默认 3–25）和面积阈值，用完即恢复；`configs/manual/rhombo_local.json`（参见 `.example.json`）可覆盖。`oxide_shift_nm` 默认 0（自动估计在本相机上不可用）。
- **50×**：只有本机提供 `path['50x']` 时才输出层数/评分；绝不使用原相机 100× 路径。输入是 8-bit RGB，局部背景校正后传入真实 50× 像素尺寸。依赖 RAW16 的部分不启用。
- **并排复核**：左侧低倍率参考，右侧 50× 照片；可点选台阶内部作为种子、拖框排除标尺/文字，重新分析。种子失败不会跳到别的 flake。「照片归属」与「质量复核」分别保存，修改分析条件后质量复核失效。

## 标定

- **像素尺寸**：每个物镜用测微尺照片实测并保存，含分辨率；分辨率不同不继承。
- **颜色路径**（颜色校准与诊断窗口）：从均匀台阶内部提取 RGB 对比度，记录层数及来源；拟合/验证按源图片分离；10×、50× 分开；待验证参考默认不参与拟合，实验版本仅限其源图片。版本需显式启用，可回退，可导入/导出。生成的 profile 只提供路径、层数、容差和 `support_guard`（端点外不外推）；**筛选窗口始终是原版的 3–25 层，不由标定锚点的范围决定**（锚点范围只作为 `anchor_layers` 信息保存）。
- **基底漂移诊断**：对比同条件照片的 R/G、B/G 与强度变化，只提示，不改颜色。

## 地图

特征匹配（SIFT，平移模型）。新照片先与**最近放置的 8 张参考图及其重叠邻居**匹配，直到没有新匹配；若这样一张也没有，或地图只有 8 张以内，或「重新定位」，则与所有兼容参考图匹配。结果里的 `search`（`all` / `recent+neighbours`）、`references_checked`、`references_total` 记录这一过程。注意：跨越独立区域的桥接（新照片同时与两个远处区域重叠）只有全量匹配才一定发现，批量定位和自动收图使用分阶段搜索；需要完整检查时对该照片点「重新定位」。冲突、无可靠重叠、近重复（revisit）的处理不变。SIFT 特征有内存 LRU + 项目旁 `.flakeid-cache/` 磁盘缓存（可随时删除）。

重放的芯片：找不到平移重叠、但与某张已拍照片有大量一致的旋转匹配时，界面提示“像是已有区域旋转了约 N° 后的同一处”，不并图（地图仍是纯平移，`rotated_view`）。

人工修正：像素偏移、拖动叠加图、对应点；移动一张图会带着依赖它的分支。覆盖次数显示、独立 component 的统计都只反映采图覆盖。

## 结果库与导出

- Flake 结果库：搜索、筛选、排序、挑样决定（保留/待复核/拒绝）、倍率清单（已拍/待确认/需重拍/未拍）、地图重复目标建议与人工合并/撤销。
- 导出有两种布局（都保留原图字节并校验 SHA-256，`stage_x_um`/`stage_y_um` 留空）：
  - **平铺报告**（`export`，命令行 `tools/export_manual_results.py`）：`index.html`、`viewer.html`（OpenSeadragon；键盘同原版查看器：方向键切换 flake，`L` 低倍/高倍切换，数字键选照片，`Esc` 适应窗口；`R`/`r` 旋转 90°（各照片保持，对应原版 R；原版的 H/V 镜像没做：OpenSeadragon 4.1 的镜像不带动 flake 框和测距标记）；网址 `#image=…&target=…` 记住当前照片和 flake；`M` 测距：点 A、B 两点显示像素和（已标定时）µm 距离；光标读数为相对照片左上角的位置，不是载物台坐标）、`images/`、`maps/`、`flakes/`、`flakes.csv`/`terraces.csv`（原版 `FlakeSummary`/`Terrace` 列名）、`manual_flakes.csv`、`photos.csv`、`retake.csv`（未拍/需重拍/归属待确认的倍率及原因，对应原版 `<piece>_retake.csv`）、`catalogue.json`、`manifest.json`。
  - **原版 run 文件夹布局**（`export_run`，结果库按钮「导出为原版运行文件夹」）：`<name>_run_<n>/<chip>/index.html`、`<chip>/data/`（上述表格）、`<chip>/100x/`（50× 照片，用原版 `scan.image_name` 命名，如 `<chip>_F001_50x_001.tif`）、以及空的 `afm_scans/`、`afm_pgm/`、`flakes_updated/`。结果库里标为“保留”的 flake 另写入 `kept/kept_flakes.csv`（列 `piece, flake_number, flake`，原版 remeasure 的“Kept”直接读它；没有标保留的就不生成）。默认**不**写 `copy_done.json`。已读过设计器源码（afylab/flakeid-designer 的 `tools/make_designer_bundle.py`、`make_catalog_100x.py`）：它构建 run 时需要扫描程序的 tile 查看器（`index.html` 里的 `const D=` 数据）、`*_live_terraces.csv`、每张高倍照片的 `_regions.json`、载物台坐标映射（`flakeid.mm.StageMap`）和 10× 金字塔。手动显微镜没有载物台坐标和这些文件，所以**设计器不能把本导出当作扫描 run 构建**，`mark_for_designer=True` 只会让它启动一次注定失败的构建，不要用。设计器为任意显微镜照片准备了另一条路：Library › Imported flakes › Import flake（选照片、设比例尺、画/自动找轮廓、填材料和氧化层、填厚度）。导出因此另写 `<chip>/designer_import.csv`（每张 50× 照片：文件、µm/px、材料、氧化层、本程序的层数参考——未经验证）和 `designer_import.txt`（操作说明），供在那个窗口里对照填写。

## 批量重分析与演示

- 照片 → 批量分析已有照片（或 `tools/analyze_manual_project.py`）：逐张保存检查点，可取消、重试失败/回退、续跑；参数配方变化时拒绝续跑。
- 欢迎页「无需相机，打开合成演示」：生成后自动进入同一逐步引导；通过真实的 `import_capture → analyze_record → Locator` 路径导入合成照片；比例尺与 profile 与真实项目隔离，报告标 simulation。

## 命令行工具

`python -m flakeid.manual detect|match|terraces|gui …`；`tools/check_manual_*.py`（对一个照片目录回放各阶段，输出目录必须为空）；`tools/export_manual_results.py`；`tools/export_manual_labels.py`（决定 → 原版评分器的标签）；`tools/analyze_manual_project.py`；`tools/check_manual_feature_cache.py`。

## 测试

`python -m unittest discover -s tests`。没有 tkinter 的机器上逻辑测试照常运行，窗口测试被跳过（`tests/tkhelper.py`）；有 Tk 的机器（无显示器时 `xvfb-run -a`）会跑全部窗口测试。测试用 `tests/test_manual.py` 的 `TEST_TMP`，不要往仓库写 `results/`。保持 Python 3.8 语法（原扫描 PC 为 Win7 / Python 3.8）。

## 尚未验证

窗口界面在真实 Windows 机器上的完整操作、相机连续写入、真实连续拍摄的拼图精度、本机 10×/50× 颜色路径的层数准确度（缺实测 µm/px 与已知层数样本）、导出对设计器的兼容性。详见 [后续开发](manual-microscope-next-steps.md)。
