# 手动显微镜：5× / 10× 拼接与 contrast 调参

本机 RGB 颜色路径、样本管理、独立验证与基底漂移诊断见 [第九版说明](manual-microscope-v9.md)。入口为采集页“颜色校准与诊断”。

低倍率/50× 并排复核、人工选点和质量确认见 [第八版说明](manual-microscope-v8.md)。

识别流程与本机 50× 详细分析见 [第七版说明](manual-microscope-v7.md)：包含按物镜的像素标定、统一自动/手动分析及筛选回退提示。本机不需要 100× 物镜。

**当前默认入口为 [第六版简化界面](manual-microscope-v6.md)**：日常操作使用“采集、地图、照片”，参数与分析位于右上角“高级工具”。首次使用请先看第六版说明；下方保留旧版本与算法操作参考。

默认入口现为 [第四版 Run 采图工作台](manual-microscope-v4.md)，支持相机文件夹自动收图和当前 flake 的多倍率采图归档。日常操作先看该说明。
局部地图、回访提示及人工拼接见 [第五版说明](manual-microscope-v5.md)。

当前为第二版，已加入可保存的项目、多选区与跨倍率定位。请先看 [第二版使用说明](manual-microscope-v2.md)，其中包含本批真实照片示例项目的打开步骤。下面保留基础单图和同倍率拼图的操作说明。
第三版已新增自动均匀区域提议及可选的层数参考试验，见 [第三版说明](manual-microscope-v3.md)。分割仍需人工检查，层数未经独立验证。

## 当前可用功能

本机已准备 `.venv` 运行环境，可以在仓库根目录双击 `run_manual.bat` 打开桌面窗口，也可以在 PowerShell 执行：

```powershell
.\.venv\Scripts\python.exe -m flakeid.manual gui
```

首版支持导入同一物镜下的重叠照片，无载物台坐标拼接，以及基于新设备照片调节 contrast 候选检测。原图保留不变，所有输出写到用户选择的空文件夹。

界面暂用英文；当前只支持 8 位三通道 RGB 照片（JPEG、PNG、BMP、TIFF）。16 位、RAW、灰度和透明通道图需要先在相机软件中按固定设置导出 RGB 照片。不要对每张图分别自动拉伸亮度或增强对比度。

## 推荐拍摄方式

- 同倍率拼图每批只使用一个物镜和固定的相机分辨率、方向。5× 和 10× 分别拼图；不同倍率通过 Links 页定位关联。
- 尽量固定曝光、增益、白平衡和照明。保证清晰对焦，避免饱和与相机软件中的文字、比例尺覆盖匹配区域。
- 相邻视野建议从约 30%–40% 重叠开始尝试，并让重叠中包含可辨识的 flake 或样品特征。这是采集建议，实际最低重叠需要用本设备验证；纯基底区域可能无法定位。
- 初次使用先用 3–10 张照片验证。当前比较所有图片对，图片数增加时耗时按平方增长。

发现有用候选时，仍按既定流程在当前位置切换所需物镜、对焦和拍照，然后返回探索倍率继续移动。第二版可通过项目保存手动目标 ID 和跨倍率照片关联；全景地图与回访定位仍待后续完善。

## 窗口操作

1. 点击 **Choose photos / open a map**，选取同一物镜的照片。列表中点击图片可查看原图。
2. 填写 `objective`（如 `5x` 或 `10x`）。`pixel_um` 为该配置实测的每像素微米数；未知时留空，软件仅使用像素坐标和面积。
3. 点击 **Stitch all selected photos...**，选择空输出文件夹。列表中的全部照片都会参与拼接。
4. 完成后打开输出文件夹中的 `map_01.png`。如果有多张 `map_XX.png`，说明存在彼此未连接的区域，不应推断它们之间的位置。`stitch.json` 记录匹配、拒绝原因和相对位置。冲突关系图只写报告，不生成误导性的拼图。
5. 使用 **Choose photos / open a map** 打开拼图或单张照片，调整检测参数，点击 **Preview candidates on current photo** 查看框选候选。窗口底部显示生效的 contrast 阈值和噪声估计。
6. 如果自动背景估计不合适，先点击 **Show original**，到 **Regions** 选择 **Bare substrate**，拖动矩形框选干净、均匀的裸基底，再预览。一个选区使用 RGB 中位值；三个不共线选区可拟合照明平面。**Clear substrate ROI** 清空基底选区并恢复自动背景。
7. 点击 **Save settings** 保存当前物镜设置，后续用 **Load settings** 恢复。点击 **Export current analysis...** 保存标注图、contrast 热图、候选 CSV、原始 contrast 数组及本次实际使用参数。

鼠标滚轮缩放图片，滚动条用于查看大图细节，**Fit image** 恢复适应窗口。候选预览后，**Show contrast heatmap** 可切换到 contrast 热图；框选基底前用 **Show original** 返回原图。

所有自动匹配的拼接缝都需要检查。当前不提供同倍率地图 tile 的手动拖动校正，匹配失败时先补拍有特征的过渡视野、移除模糊照片或分组处理。跨倍率视野的位置可以通过 Links 页手画修正。不要通过持续降低匹配门槛强行连图。

## 怎样调整新显微镜参数

contrast 定义为逐通道 `C = I / I_substrate - 1`，界面阈值作用于 RGB 向量长度 `sqrt(Cr² + Cg² + Cb²)`。因此 `0.06` 不是灰度亮度差 6%，而是三个通道合成后的阈值。这里使用导出照片的像素值，尚未对新相机做线性化或物理颜色标定。

| 参数 | 作用 | 调整方法 |
| --- | --- | --- |
| `min_contrast` | 候选最小 RGB contrast | 默认 0.06。漏掉肉眼可见的弱候选时降低，噪点过多时提高 |
| `noise_sigma` | 根据背景噪声提高检测门槛 | 生效阈值为 `max(min_contrast, noise_sigma × RGB噪声向量长度)`；降低 contrast 后没变化时检查噪声门槛 |
| `min_area_px` | 最小连通区域面积，单位 px² | 去除小噪点；按物镜和图像分辨率分别调整 |
| `background_sigma_px` | 自动背景平滑尺度，单位 px | 应大于目标 flake 的典型尺寸；太小会把大 flake 当作背景，太大可能残留照明不均 |
| `smooth_sigma_px` | contrast 检测前平滑尺度，单位 px | 增大可抑制噪声，但会损失小目标和细节 |
| `border_px` | 排除图片和无覆盖区附近的边缘 | 边缘伪影多时提高；排除区域中的目标不会被检测 |
| `pixel_um` | 可选像素尺寸标定 | 未知时留空；实测后候选面积可换算为 µm²，不会自动获得载物台坐标 |

自动背景假定照片中存在足够的裸基底；大片材料、强烈渐变和不同图之间的曝光差会影响结果。拼图接缝可能成为误检，推荐先在原始单图上调参，再检查拼图上的结果。饱和像素、过暗像素及地图无覆盖区不参与检测。候选包括灰尘、残胶等高对比区域，需要人工判断。

5× 与 10× 的模板见 `configs/manual/5x.json` 和 `configs/manual/10x.json`。它们只标注物镜名称，检测默认值相同，**不代表已针对你们的设备调好参数**。用真实照片分别调整并另存。

## 命令行

```powershell
# 创建一份不假定像素尺寸的新设置
.\.venv\Scripts\python.exe -m flakeid.manual init my_5x.json --objective 5x

# 无载物台坐标拼接；同一倍率，不包含标注图或旧输出
.\.venv\Scripts\python.exe -m flakeid.manual stitch "D:\photos\5x\*.jpg" --settings my_5x.json -o results\map5x

# 检测并调节阈值。自动读取同目录下 map_01_mask.png 覆盖掩码
.\.venv\Scripts\python.exe -m flakeid.manual detect results\map5x\map_01.png --settings my_5x.json --min-contrast 0.04 --min-area-px 50 -o results\tuning01

# 用原图坐标指定裸基底参考选区 X Y W H
.\.venv\Scripts\python.exe -m flakeid.manual detect "D:\photos\5x\001.jpg" --settings my_5x.json --substrate 100 100 80 80 -o results\tuning02
```

命令行覆盖的参数会记录在 `analysis.json`，不会覆盖原设置文件。`stitch` 返回码 2 表示有多个未连接区域或冲突图，0 表示生成一个地图（仍需检查拼接），1 表示输入/处理错误。

## 输出及当前限制

- `map_XX.png` / `map_XX_mask.png`：原始分辨率的拼图及覆盖掩码。缺失位置是黑色，掩码用于区分缺失区域和真实像素。
- `stitch.json`：图片绝对路径、物镜配置、匹配指标、连接关系、地图中的相对像素位置。拼接按整数像素放置，以避免插值改变原始颜色；位置误差仍需用实际图片评估。
- `candidates.png`：候选框和本次分析序号；重新分析可能重新编号，尚不是持久候选 ID。
- `contrast.png`：contrast 向量长度热图，显示上限为本次生效阈值的三倍。
- `contrast_rgb.npz`：带正负号的 RGB contrast 数组和有效区域掩码，排除位置填 NaN。
- `candidates.csv` / `analysis.json`：候选像素位置、面积、RGB contrast，以及参数、选区和阈值记录。

目前的匹配只接受近似平移；明显旋转、缩放变化会被拒绝。默认最大地图为 4000 万像素，峰值内存还包含若干工作数组，大图需分组。高级匹配设置可在 JSON 中修改，但应先用小组真实照片验证。

这一阶段检测的是未经厚度标定的 contrast 候选，不输出厚度结论，也不使用原设备的学习评分。后续将依据本设备的图像、材料/基底和标定样品，接入经过验证的分割与厚度模型；之后再完成稳定候选 ID、多倍率归档与增量地图。

新机器安装：准备 Python 3.12，然后在仓库运行 `py -3.12 -m venv .venv` 和 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`。本机已完成。测试命令：`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`。
