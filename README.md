# video-to-9:16.ts

批量把视频转成 Manager 背景视频使用的 **720×1280（9:16）竖屏 TS**：完整保留原画面并居中，上下填充纯黑，H.264 视频 + AAC 音频，硬件编码优先、失败自动回退软件编码。

仓库名称按要求为 `video-to-9:16.ts`。Skill 标识使用兼容格式 `video-to-9-16-ts`。

## 特性

- 零参数默认模式：视频放进 `input/`，成品自动输出到 `output/`
- 一次处理多个文件或整个文件夹（可选递归）
- 720×1280、MPEG-TS、H.264 High、AAC
- 完整画面按比例缩放居中，空余区域纯黑；支持 16:9、4:3 等横屏画幅
- 默认优先 `h264_videotoolbox`，失败自动切换 `libx264`
- 正常 AAC 音轨直接拷贝；非 AAC 或带明显负时间戳预卷的裁剪片段自动转为 AAC 192k
- 默认跳过已有成品，不覆盖、不改源文件
- 先写 `*.part`，校验通过后才改名为正式 `.ts`；失败或中断自动清理
- 自动核对封装、编码、分辨率、时长、音轨、包数量和 10%/50%/90% 黑边
- 可选保存 3 张预览帧，便于人工快速复核
- 默认完整校验整段解码和音轨逐帧内容，`--fast` 可跳过这两项

## 环境要求

- Python 3.9+
- `ffmpeg` 与 `ffprobe` 已加入 `PATH`
- 至少一个 H.264 编码器：macOS 通常有 `h264_videotoolbox` 与 `libx264`；其他系统使用 `libx264`

检查环境：

```bash
ffmpeg -version
ffprobe -version
ffmpeg -hide_banner -encoders | grep -E "h264_videotoolbox|libx264| aac "
```

## 快速开始（默认目录，无需填写路径）

仓库自带 `input/` 和 `output/` 两个目录：

1. 把视频放进 `input/`（可一次放多个）
2. 运行：

```bash
python3 scripts/video_to_9x16.py
```

成品会自动出现在 `output/`，不需要填写输入目录和输出目录。

先看计划不转码：

```bash
python3 scripts/video_to_9x16.py --dry-run
```

保存预览帧：

```bash
python3 scripts/video_to_9x16.py --preview-dir "/tmp/video_to_9x16_previews"
```

### 指定其他目录（可选）

仍然支持手动传输入目录、输出目录：

```bash
python3 scripts/video_to_9x16.py "/path/to/input_videos" \
  -o "/path/to/output" \
  --preview-dir "/tmp/video_to_9x16_previews"
```

如果只传输入目录、不传 `-o`，成品仍会输出到仓库的 `output/`。也可以用环境变量 `VIDEO_TO_9X16_INPUT_DIR` 和 `VIDEO_TO_9X16_OUTPUT_DIR` 修改默认目录。

默认输出文件名：

```text
背景视频_{源文件名}_竖屏_TS_H264.ts
```

例如 `阿托查号沉船寻宝.mp4` 会生成 `背景视频_阿托查号沉船寻宝_竖屏_TS_H264.ts`。

### 先预演

```bash
python3 scripts/video_to_9x16.py --dry-run
```

预演只列出每个输入将对应的输出文件，以及“待转换 / 已存在将跳过 / 将覆盖”，不会开始编码。

### 自定义文件名

`--name-template` 支持 `{stem}`（源文件名，不含扩展名）和 `{index}`（序号，可用 `{index:02d}`）：

```bash
python3 scripts/video_to_9x16.py a.mp4 b.mp4 -o ~/输出目录 \
  --name-template "背景视频_{index:02d}_{stem}_竖屏_TS_H264.ts"
```

模板没有以 `.ts` 结尾时会自动补上。若两个输入生成同一个输出名，脚本会在开始前报错，不会互相覆盖。

### 覆盖已有成品

默认跳过已存在的输出文件。确认要替换时才加：

```bash
python3 scripts/video_to_9x16.py a.mp4 -o ~/输出目录 --overwrite
```

覆盖也是先写临时文件并校验，通过后才替换旧成品；校验失败时旧成品保留。

## 参数

| 参数 | 说明 |
|---|---|
| `inputs` | 可选，一个或多个视频文件/文件夹；不传时默认读取仓库 `input/` |
| `-o, --output-dir` | 可选，成品输出目录；不传时默认输出到仓库 `output/` |
| `--name-template` | 输出命名模板，默认 `背景视频_{stem}_竖屏_TS_H264.ts` |
| `--encoder auto\|videotoolbox\|libx264` | 默认 `auto`：硬件优先、失败回退软件 |
| `--overwrite` | 允许替换已有成品；默认跳过 |
| `--recursive` | 文件夹输入时递归查找子目录 |
| `--fast` | 跳过整段解码和音轨逐帧复核，仍检查规格、包数、时长、黑边 |
| `--preview-dir DIR` | 保存每段 10%/50%/90% 抽帧 JPG 到指定目录 |
| `--dry-run` | 只列出计划和跳过状态 |
| `--fail-fast` | 遇到第一个失败后停止后续视频 |
| `--quiet` | 不显示单文件进度和细节，只输出汇总 |
| `--version` | 显示版本 |

退出码：`0` 全部成功或跳过；`1` 至少一个视频失败；`2` 参数或环境错误；`130` 用户中断。

## 转换行为

### 画面

```text
scale=720:1280:force_original_aspect_ratio=decrease:flags=lanczos,
pad=720:1280:(ow-iw)/2:(oh-ih)/2:color=black,
setsar=1,format=yuv420p
```

- 16:9 横屏源：画面缩放为 720×405，垂直居中，上下纯黑
- 4:3 横屏源：画面缩放为 720×540，垂直居中，上下纯黑
- 竖屏源：按比例缩放居中，多余区域纯黑
- 不做模糊背景，不裁切，不烧录字幕

### 编码

- 硬件：`h264_videotoolbox`，`-b:v 2000k -maxrate 2600k -bufsize 4000k -profile:v high -level 4.0 -realtime 0`
- 软件：`libx264 -preset medium -crf 20 -maxrate 2600k -bufsize 5200k -profile:v high -level 4.0 -bf 0`
- 音频：源为 AAC 且没有明显负时间戳预卷时 `-c:a copy`；否则 `-c:a aac -b:a 192k -ac 2 -ar 44100`
- 封装：`-muxdelay 0 -muxpreload 0 -f mpegts`

硬件编码失败（包括编码错误或校验失败）时，会自动删除临时文件并改用软件编码重试。

### 自动校验

校验不通过不会生成正式成品。默认检查：

1. 封装包含 `mpegts`
2. 视频编码为 `h264`，分辨率为 720×1280
3. 音频编码为 `aac`
4. 成品总时长与源时长偏差不超过 0.25 秒；音轨时长偏差不超过 0.3 秒
5. 起始时间偏移不超过 0.15 秒
6. 视频有效包数量与源一致
7. 音频直接拷贝时，音频包数量、声道数、采样率与源一致
8. 整段解码无错误（`--fast` 可跳过）
9. 音频直接拷贝时，逐帧解码内容与源一致；允许 TS 封装造成的一帧首尾填充（`--fast` 可跳过）
10. 在 10%、50%、90% 处抽 3 帧，检查上下（及左右，如有）黑边区域像素值不超过 4；该容差只用于吸收 H.264 解码舍入噪声，模糊背景或真实画面会明显超过阈值

## 作为 Skill 使用

仓库根目录包含 `SKILL.md`。在项目根目录执行以下命令即可建立 Skill 入口：

```bash
mkdir -p .workbuddy-ai/skills
ln -sfn "$(pwd)/path/to/video-to-9:16.ts" \
  ".workbuddy-ai/skills/video-to-9-16-ts"
```

如果当前就在仓库根目录，可直接用 `"$(pwd)"` 作为链接目标。之后可直接对助手说“把这几个视频转成竖屏 TS 背景素材”，由 Skill 调用脚本、检查结果并更新项目记录。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

当前 11 项端到端测试覆盖：预演、无参数默认目录、默认目录缺失提示、硬件编码与抽帧、软件编码、跳过与覆盖、重名拒绝、无音频拒绝、4:3 完整画面、负时间戳预卷裁剪片段、自定义命名。

## 限制与待验证

- 不提供网页界面，按顺序逐个转码；超长视频请放到后台运行并等待完成
- 不负责上传 Manager；Manager 实际上传与播放效果需要单独验证
- 源视频没有音频流会直接报错，不会静默生成无声成品
- 带明显负时间戳预卷的裁剪片段会重新编码 AAC 音轨，不是逐包拷贝
- 源音频不是 AAC 时会转为 AAC 192k
- 抽帧只做黑边和完整性自动检查；关键内容是否被源画面自身裁切，需要人工抽查预览帧

详细规格见 [references/format-spec.md](references/format-spec.md)。

## License

MIT License，详见 [LICENSE](LICENSE)。
