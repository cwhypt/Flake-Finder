# 目标显微镜的参考标注来源

`target-microscope-agent-reference.csv` 转录自用户在本会话提供的其他 agent 的识别表，与用户上传的 `OneDrive_2026-12-16.zip` 对照使用。它是待核对的参考，不是独立测量的层数真值，也不代表本项目已经验证了这些层数或评分。

共 15 条 layer 行，涉及 3 张 50× 照片中的 10 个不同 flake。一个 flake 可以包含多个 layer/terrace，不能把多行理解为不同 flake。`share_of_layer_pct` 沿用原表，未提供的层数比例保持缺失，不强行凑满 100%。`N_cont` 和 `flake_integer_score` 保留原值，但其计算方法和标定依据未知。

原表最后一行 `layer=4, image=50x 2 9, flake_id=2` 只提供到 `flake_integer_score=0.82`，没有坐标。CSV 中该行的坐标沿用同图同 flake 的其他行，并在 `coordinate_source` 标为 `inherited_from_same_image_flake_id`。其他坐标直接来自原表，单位是原图像素；不假设物理像素尺寸或载物台位置。

原始照片保存在本地被 Git 忽略的 `testing images/target-microscope/`，检查输出位于 `results/target-microscope-review/`。ZIP 不包含已知的层数标定说明、AFM/Raman 真值、相机响应信息或拍摄参数；不能仅凭图像文件名里的 `mono` 或本表完成独立的单层确认。
