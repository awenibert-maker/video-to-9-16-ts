# 格式与校验规范

## 目标格式

| 项目 | 值 |
|---|---|
| 画布 | 720×1280（9:16） |
| 封装 | MPEG-TS |
| 视频编码 | H.264 High，yuv420p |
| 视频码率 | 约 2000 kbps，峰值 2600 kbps |
| 帧率 | 保持源帧率 |
| 音频编码 | AAC LC；正常 AAC 直接拷贝，否则 AAC 192k |
| 声道/采样率 | 正常 AAC 保持源参数；转码时双声道 44.1 kHz |
| 起始时间 | 0 附近（允许不超过 0.15 秒的封装偏移） |
| 时长 | 与源一致，总时长偏差 ≤ 0.25 秒 |
| 画面布局 | 完整源画面等比缩放居中，空余区域纯黑 |

## 画面滤镜

```text
scale=720:1280:force_original_aspect_ratio=decrease:flags=lanczos,
pad=720:1280:(ow-iw)/2:(oh-ih)/2:color=black,
setsar=1,format=yuv420p
```

常用结果：

- 1280×720 → 720×405，居中，上下各约 437/438 像素黑边
- 640×480 → 720×540，居中，上下各 370 像素黑边
- 720×1280 → 720×1280，无黑边

## 编码命令骨架

```bash
ffmpeg -hide_banner -y -nostdin -i INPUT \
  -vf "scale=720:1280:force_original_aspect_ratio=decrease:flags=lanczos,pad=720:1280:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,format=yuv420p" \
  -map 0:v:0 -map 0:a:0 \
  -c:v h264_videotoolbox -allow_sw 0 -b:v 2000k -maxrate 2600k -bufsize 4000k \
  -profile:v high -level 4.0 -realtime 0 \
  -c:a copy \
  -muxdelay 0 -muxpreload 0 -f mpegts OUTPUT.ts.part
```

硬件不可用或校验失败时改用：

```text
-c:v libx264 -preset medium -crf 20 -maxrate 2600k -bufsize 5200k
-profile:v high -level 4.0 -pix_fmt yuv420p -bf 0
```

音频规则：

- 源音频编码是 `aac`，且开头没有小于 -0.1 秒的负时间戳包：`-c:a copy`
- 源音频不是 `aac`：`-c:a aac -b:a 192k -ac 2 -ar 44100`
- 源音频是 `aac`，但开头有小于 -0.1 秒的负时间戳预卷（常见于 `-c copy` 裁剪出的片段）：重新编码为 AAC 192k，避免把预卷一起带入成品导致时长变长

## 安全写入

1. 输出先写到 `正式文件名.ts.part`
2. 全部校验通过后执行原子改名 `os.replace(part, final)`
3. 校验失败、编码失败或中断时删除 `.part`
4. 默认遇到已存在的正式文件直接跳过；`--overwrite` 时也要等新文件校验通过后才替换旧文件

## 自动校验项

- `format_name` 包含 `mpegts`
- 视频编码 `h264`，尺寸 720×1280
- 音频编码 `aac`
- 总时长与源偏差 ≤ 0.25 秒
- 音轨时长与源偏差 ≤ 0.3 秒
- 起始时间偏移 ≤ 0.15 秒
- 视频有效包数与源一致；裁剪片段会排除负时间戳预卷包后再比较
- 音频直接拷贝时：音频包数、声道数、采样率与源一致
- 整段 `ffmpeg -v error -xerror -i OUTPUT -f null -` 返回成功且无错误输出（`--fast` 跳过）
- 音频直接拷贝时：逐帧解码 PCM 哈希与源一致；允许 TS 封装在开头或结尾多出填充帧（`--fast` 跳过）
- 10%、50%、90% 三帧抽检：黑边区域最大灰度值不超过 4（吸收 H.264 解码舍入噪声）

## 已知边界

- 本工具不裁剪、不截取、不烧录字幕
- 源视频无音频流会报错
- 批处理按顺序执行，不并行编码
- 抽帧自动检查只验证黑边和可解码性，不替代人工内容复核
