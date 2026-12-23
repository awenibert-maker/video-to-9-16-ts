---
name: video-to-9-16-ts
description: Batch-convert videos into 720x1280 9:16 Manager background MPEG-TS assets with H.264 video, AAC audio, the full source frame centered on pure black bars, hardware-first encoding, software fallback, and automatic validation. Use when the user asks to convert one or more videos into vertical 9:16 TS files, batch prepare Manager background videos, or verify/naming such outputs.
---

# Video to 9:16 TS

把横屏或其他画幅的视频批量转为 Manager 背景视频使用的 9:16 竖屏 TS 素材。仓库名称按项目要求为 `video-to-9:16.ts`；Skill 标识使用兼容格式 `video-to-9-16-ts`。

## 默认规格

- 画布：720×1280（9:16）
- 封装：MPEG-TS（`.ts`）
- 视频：H.264 High，yuv420p
- 音频：AAC；源为正常 AAC 时直接拷贝，源不是 AAC 或带明显负时间戳预卷时转为 AAC 192k
- 画面：完整保留源画面，按比例缩放并水平、垂直居中；空余区域填**纯黑**，不使用模糊背景
- 时长：保留完整时长和原帧率，不裁剪、不截取
- 编码：优先硬件 `h264_videotoolbox`，失败自动回退软件 `libx264`
- 命名：默认 `背景视频_{stem}_竖屏_TS_H264.ts`

## 工作流程

1. 确认视频和输出位置。**如果不知道视频素材所在的文件夹或路径，先停下来问一句**：给出一个可填写文件夹地址/文件路径的输入框，或引导用户直接把视频作为附件添加；不要自行猜测路径，也不要扫描 Downloads、桌面等常见目录。拿到路径后再继续。用户未指定输出位置时，默认把视频放进仓库 `input/`，成品输出到仓库 `output/`；默认主题取源文件名（不含扩展名）。源文件名很乱时，先与用户确认主题，或让用户重命名源文件。
2. 用户指定其他输出目录（例如项目里的知识陪看素材目录）时，用 `-o` 覆盖默认 `output/`。
3. 运行批量脚本：

```bash
# 默认模式：input/ -> output/，无需填写路径
python3 scripts/video_to_9x16.py

# 指定目录时
python3 scripts/video_to_9x16.py "/path/to/inputs" \
  -o "/path/to/output" \
  --preview-dir "/tmp/video_to_9x16_previews"
```

4. 多个视频或总时长较长时，用后台任务运行并等待完成；不要轮询，也不要在汇总出现前声称完成。
5. 结束后读取汇总，报告成功、跳过、失败数量，以及每个成品的路径、时长、大小、实际编码器和校验结果。失败项说明原因，不要把 `.part` 当成成品。
6. 在项目内使用时，更新项目资产索引、`项目记忆库.md` 和 `项目记忆库/历史记录.md`，记录输出路径、规格与验证结果。
7. Manager 的实际上传、兼容性和播放效果没有测试时，明确标记为待验证。

## 安全与边界

- 不修改、不删除源文件；默认跳过已存在的成品，只有用户明确要求替换时才加 `--overwrite`。
- 转码先写入 `*.part`，全部校验通过后才原子改名为正式 `.ts`；中断或失败时清理临时文件。
- 不裁剪视频。用户没有明确要求时，始终从源文件开头转换，不按外部链接时间点截取。
- 不把预览帧、测试视频或临时文件混入最终资产目录；`--preview-dir` 指向临时目录或单独的检查目录。
- 源视频没有音频流时脚本会报错，因为默认要求保留音轨；不要静默生成无声成品。
- 不把视频素材、密钥或真实平台凭据提交进仓库。
- 脚本不负责上传 Manager，也不做网页界面。

## 常用命令

```bash
# 默认模式：视频放进 input/，成品自动出现在 output/
python3 scripts/video_to_9x16.py

# 只预演，不转码
python3 scripts/video_to_9x16.py --dry-run

# 指定输入目录（输出仍默认到 output/）
python3 scripts/video_to_9x16.py ~/Downloads/待转视频

# 指定输入和输出目录
python3 scripts/video_to_9x16.py ~/Downloads/待转视频 -o ~/输出目录

# 自定义命名
python3 scripts/video_to_9x16.py a.mp4 b.mp4 -o ~/输出目录 \
  --name-template "背景视频_{stem}_竖屏_TS_H264.ts"

# 快速校验（跳过整段解码和音轨逐帧复核）
python3 scripts/video_to_9x16.py a.mp4 -o ~/输出目录 --fast
```

更多参数见 [README.md](README.md)，编码与校验细节见 [references/format-spec.md](references/format-spec.md)。
