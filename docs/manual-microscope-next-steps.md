# 手动显微镜移植：下一步开发（交接）

## 第十三版更新

欢迎页加入一键合成演示，实际经过收图、地图和 50× 分析代码，默认照片归属待确认，隔离真实 profile/相机文件夹。新建/打开/演示前暂停发现并保存原队列，取消对话框恢复监听。详见 [第十三版](manual-microscope-v13.md)。演示不是物理准确度验证。

## 第十二版更新

已有照片可按样品/倍率批量重分析，逐图保存、取消、重试失败/回退、断点继续，并检查续跑参数配方。不会重建 flake 或改变归属/地图；重新分析使旧质量复核失效。真实两张 50× 和一张 10× 的演示副本已回放，仍使用临时比例尺。详见 [第十二版](manual-microscope-v12.md)。

## 第十一版更新

继续增加了精度保持的 SIFT 磁盘缓存/LRU、覆盖 mask 校验、暂停原因展示与窗口回调清理。所有兼容参考仍完整检查；9 张实图的特征准备从约 5.15s 到重开缓存约 0.20s，不能解读为完整拼接速度。快速上手已合并为当前流程，详见 [第十一版](manual-microscope-v11.md)。

## 第十版更新

已增加 flake 结果库、原版字段导出、离线 OpenSeadragon 查看器、倍率完成清单，以及地图重复目标建议/人工合并/撤销。保留原图、来源、稳定 ID、采图队列旧 ID 的 alias 和空间链接；地图坐标不写入 stage 列。详见 [第十版说明](manual-microscope-v10.md)。下一阶段优先真实连续采图验证、结果库易用性与地图性能；可靠层数准确度仍等待实测比例尺及独立样本。

## 第九版更新

已实现本机颜色校准工具：按图分离拟合/验证，10× 复用原预处理、50× 复用高倍率颜色模式，生成带范围/来源的实验版本，显式启用和回退，并诊断基底颜色/强度漂移。待验证参考默认不拟合，实验拟合仅限来源图片。详见 [第九版说明](manual-microscope-v9.md)。下一步可做原版 flake 级导出；实测比例尺、可靠层数锚点与独立验证仍缺，工具完成不代表本机层数已准确。

## 第八版更新

已增加低倍率/50× 并排复核、传入原分析引擎的人工种子点、排除框及独立质量复核。种子失败时不再自动切换到别的 flake；编辑或重分析会清除旧质量复核。详见 [第八版说明](manual-microscope-v8.md)。下一步优先本机颜色路径校准/漂移诊断工具与原版 flake 导出格式，仍需实测比例尺和独立层数样本。

## Windows 接手更新：第七版

已统一自动收图和手动重分析入口；加入按物镜及分辨率保存的像素标定；50× 已通过适配器调用原版高倍率几何/clean-area 分析。日常界面移除 100× 选择，使用独立 50× 参数，不冒用原相机颜色路径。详见 [第七版说明](manual-microscope-v7.md)。下方保留原交接记录作为背景。

后续优先：实测像素尺寸；本机颜色路径及漂移诊断工具；自动台阶的人工选点修正。此前“Tk 未运行”和“手动识别覆盖排序”的限制已处理；原版颜色路径未经本机验证的限制仍存在。实际图片回放使用临时比例尺，不能当作定量标定。

原则（用户确定）：**只把显微镜操作流程（自动 → 手动）改掉；分析、评分、厚度、导出等都从原项目逐步接入，参数本地化。先做 rhombohedral graphite（graphite / 285 nm 氧化层）。**

## 已完成（分支 manual-microscope/ui-workspace，提交 ef709ab）

- `flakeid/manual/screening.py`：把手动照片交给原版 `find_flakes(..., rhombo=...)` + `rhombo.select`，输出排序后的候选；`configs/manual/rhombo_local.json` 可覆盖相机相关常量（路径、容差、层数窗口、面积阈值），用完恢复。
- `acquisition.import_capture`：探索照片在样品设置了材料/氧化层后用 rhombo 排序，缺信息或出错时退回原来的对比度色块并写入 `record['screening_warning']`。
- 采集页（`workspace.py` 的采集设置里）：材料 / 氧化层 / 是否 rhombo 排序；候选列表多了层数、核心面积列。
- `tests/test_manual_screening.py`（7 个，合成样张）。

## 已知限制 / 未验证（先处理这些）

1. **Tk 界面没跑过。** 开发环境没有 tkinter，`workbench.py` / `workspace.py` 的改动只做了 Python 3.8 语法检查。请在 Windows 上跑 `python -m unittest discover -s tests`（应有 4 个 Tk 测试 + `test_manual_workspace`），并手动打开 `run_manual.bat` 检查：采集设置新增的一行、候选列表 5 列的宽度、保留候选后目标记录。
2. **物镜真实 µm/px 未知。** 没有 `Settings.pixel_um` 就不会排序（会退回色块）。确认 pixel_um 在界面哪里输入、是否按物镜保存（`capture_profiles`），必要时加一个用标尺/台阶测微尺的标定入口。测试里用的 0.5 µm/px 只是占位。
3. **颜色路径未在 3–25 层上验证。** 数据集（`OneDrive_2026-12-16.zip`，17 张）里 10× 照片最强的片子只有约 1–2.5 层（距原路径 0.02–0.06），没有 rhombo 窗口内的片子，所以"选中"只在合成图上测过。
4. `oxide_shift_nm: "auto"` 在这台相机上不可用：衬底 R/G≈1.1–1.3，而原标定相机是 0.504（白平衡不同，原函数拟合误差 0.11–0.21，阈值 0.004）。默认用 0。
5. 工作台里"识别当前照片中的候选"按钮仍走色块分析，会覆盖排序后的列表；排序结果为 0 个时界面只显示 0 个候选，色块只留在 `detection['blob_candidates']`。

## 建议的开发顺序

### A. 本地化 rhombo 颜色路径（最优先，决定筛选是否可信）
- 需要：几张已知层数（最好 3–25 层，含 rhombo 目标）的 10× 照片 + 标注。用户之前的工具 `…/9 UCSB rhombohedral/flake_finder/calibration.json`（绿通道锚点，90 nm 氧化层，N=1…4）可参考，其 README 提到相机自动色彩校正漂移与 `adapt_colour`。
- 做一个小工具（`tools/` 或 `flakeid/manual/` 内）：从标注区域取对比度向量 → 生成 `PATH["10x"]`/`PATH_LAYERS` 写入 `rhombo_local.json`；用 `screening.colour_report` 检查强对比片子离路径多远。
- 加相机颜色漂移检查（同一衬底在不同照片间的 R/G、B/G 变化超限时警告）。
- 验收：带标注的照片上，窗口内片子的 `layers` 与标注一致（±1–2 层），窗口外的被排除。

### B. 详细照片（50× / 100×）接入原版分析
- 原版：`flakeid/hundred.py`（`analyse`、`branch100`、`rhombo_verdict`）、`screen100.py`、`rhombo.score100/tier100`、`PATH["100x"]`。手动照片是 8-bit RGB，原 100× 流程用 RAW16 线性数据，`_flatten`/`substrate_of_frames` 等需要适配。
- 在 `acquisition` 的 detail 模式下对照片运行，写入 `record['detail_analysis']`，在"待确认照片"里显示层数、clean 面积、tier；同样要有回退和本地化 profile。
- 按用户要求：**不要每完成一个倍率的全部扫描再切换物镜**；做物镜阶梯（10× 找到 → 50× → 100×）的自动推进提示，并支持对同一 flake 的多张详细照片批量确认。

### C. flake 级导出、命名与去重
- 现在只有候选列表，没有原版风格的 flake/terrace CSV、命名和跨照片去重（文档承诺过去重但未实现）。复用 `FlakeResult.to_csv` 的列，用局部地图坐标做跨照片去重，台面坐标（stage）来自地图而非电动台。

### D. 性能与操作细节
- `localmap.Locator` 对每张新探索照片和所有已放置照片两两匹配：合成测试约 0.18 s/对，50 张参考约 9 s，150 张约 26 s。改为先试相邻/最近放置的照片，失败再全量。
- 实际拍摄倍率下拉框需要手动同步；Capturing ≠ Explore 且无目标时 `tick` 会静默暂停；探索倍率限 5×/10×。
- 地图页增加覆盖范围显示。
- 合并 `docs/manual-microscope-v2…v6.md`。
- `contrast.detect` 在 OpenCV 5.1 上对 `docs/target-microscope-photo-review.md` 中的三张 50× 照片给出 345/495/745 个候选，文档写的是 305/378/679；请在用户机器上核对是否因 OpenCV 版本不同。

## 开发注意

- 不要改 `flakeid/rhombo.py` 等原模块的行为；本地化一律走 profile 覆盖（`screening.applied`）。
- 保持 Python 3.8 语法（原扫描 PC 为 Win7 / Python 3.8），目标工作站为 Win + Python 3.12。
- 测试里不要往仓库里写 `results/`（环境曾因此出现删除权限问题）；用 `tests/test_manual.py` 里的 `TEST_TMP`。
- 上一个提交的作者是 `Claude <noreply@anthropic.com>`（开发环境没有 git 身份）；接手的 agent 用自己的身份提交即可。
