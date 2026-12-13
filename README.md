# GitHub 软件内容自动化生产系统

当前仓库包含 LocalSend 与 Mate-Engine 内容项目的既有剪辑资产。本次新增 `github_content` 作为面向新 GitHub 软件项目的可续跑工作流核心；它与旧项目素材隔离。

## 运行

Python 3.10+，安装依赖：

```powershell
python -m pip install -r requirements.txt
python -m github_content init https://github.com/owner/repository
python -m github_content research projects\owner-repository
python -m github_content status projects\owner-repository
```

研究收集公开仓库元数据、README、文件树、少量候选源码、发行版、Issue，以及可选的 Discussions。若需读取 Discussions，可在当前 PowerShell 会话设置具有只读仓库访问权限的 `GITHUB_TOKEN`。收集结果写入独立项目的 `research/repository.json`，并保留许可证、版本、来源 URL、获取时间和验证状态。

收集后默认使用已登录的 Codex CLI 生成带证据 ID 的软件分析、用户痛点、限制、安全/许可证问题、安装步骤和传播角度；不需要 API Key：

```powershell
python -m github_content analyze projects\owner-repository
```

Codex 运行在只读沙箱中，任务记录和缓存保存在项目目录；在 `codex` 用量限制时不会自动切换付费 API 或重试。可用 `--provider openai-compatible --endpoint ...` 显式选择其他服务，密钥只从环境变量读取。发送前应检查源码摘录的披露范围；Codex 任务亦只提交有限摘录和证据索引。模型不能提升来源验证状态，输出保存在 `research/analysis.json`。

模型及本地 AI 的运行记录保存在项目 SQLite 中：Codex 记录可获取的输入/输出 token 与订阅调用时长；本地 TTS 和 Whisper 记录提供方、模型、输入哈希、运行时间和已知额外服务费用。TTS 音频和 Whisper 审核通过输入、模型与输出哈希命中缓存时会跳过重复推理。查看单项目统计：

```powershell
python -m github_content model-usage projects\owner-repository
```

缓存命中不增加模型运行次数。Codex 订阅额度与本地 CPU/电力不折算成按次 API 价格；未提供的 token 或性能计数保持空值。

有分析和传播角度后，用同一已登录 Codex 订阅运行 `plan` 生成分镜、旁白草稿、平台文案与软件详情页数据。分镜必须有至少 5 个镜头、总时长 30–90 秒，并且每镜只引用已验证的证据 ID；已有分镜默认不会被覆盖。

## 工作流和质量门

每个项目使用 SQLite 保存阶段状态、人工任务与事件记录；状态转换可重复执行，阶段产物保存在项目目录中。`stage ... done` 会校验上游阶段及安全、功能验证、独立 QA、交付包门槛。交付阶段只准备文件，不会发布内容、下载/重打包第三方软件，也不会自动分发软件。

阶段顺序：研究 → 知识档案 → 安全审查 → 功能验证 → 传播角度 → 分镜 → 录制 → 剪辑 → 独立 QA → 交付准备。

`knowledge/claims.json` 中每条主张应列出 `evidence_ids`。对旁白标记为 `use_in_narration: true` 的主张必须引用 `verification=verified` 的证据。校验入口：

```powershell
python -c "from pathlib import Path; from github_content.validation import validate_claim_archive; print(validate_claim_archive(Path('projects/owner-repository/research/repository.json'), Path('projects/owner-repository/knowledge/claims.json')))"
```

`task-add` 为无法自动获得的镜头建立清晰人工拍摄任务；任务包含原因、拍摄对象、操作步骤、构图及手机录屏要求。安全审查模板要求记录授权范围、隔离配置、网络策略、敏感资源保护和商业分发路线。未知软件不应在主生产机直接运行；容器也不作为完整隔离边界。

网页交互探索要求预先准备专用隔离测试 VM/浏览器服务，并由人工批准 `safety/review.json` 中的 `network_policy.egress=deny-by-default`、`enforcement=vm-firewall|vlan-firewall|isolated-vswitch` 和显式 `allowed_hosts`。主机级防火墙是强制边界；Playwright 请求拦截只是补充，不能代替网络隔离。动作文件只接受受限 JSON 操作，不执行自定义 JavaScript；导航和页面子资源请求会尝试拦截未允许主机，禁止下载、Service Worker、凭据字段和非合成数据填入。远端只提供探索截图与动作日志，不会被作为正式视频素材。连接已批准的 Playwright 服务：

```powershell
$env:GITHUB_CONTENT_PLAYWRIGHT_WS = 'ws://127.0.0.1:3000'
python -m github_content web-explore projects\owner-repository storyboard\web-actions.json capture\exploration
```

动作 JSON 示例：

```json
[
  {"type":"goto","url":"https://demo.example/"},
  {"type":"screenshot"},
  {"type":"click","selector":"text=Try demo"},
  {"type":"screenshot"}
]
```

远端服务必须监听回环接口或使用 `wss://`。Playwright Python 客户端作为可选依赖，安装位置应配置为 `D:\\CodexData\\CodexDownloads`。此适配器仅实现预部署网页的隔离探索；尚未自动部署 GitHub 项目或实现正式网页录屏。正式录屏仍需通过隔离桌面和已批准的录制方案完成。

真实录屏完成后，填写项目初始化时生成的 `storyboard/capture-map-template.json`，按分镜镜头 ID 映射实录片段的起点、焦点、字幕和素材权利来源。映射不能创建分镜中不存在的镜头，也不能替代研究证据：

```powershell
python -m github_content manifest-build projects\owner-repository storyboard\plan.json storyboard\capture-map.json storyboard\render-manifest.json
```

`capture-map.json` 示例：

```json
{
  "schema_version": 1,
  "output": "renders/final.mp4",
  "shots": {
    "real-demo-01": {
      "source": "capture/real-software-recording.mkv",
      "source_start": 0,
      "duration_seconds": 30,
      "focus": [0.65, 0.5],
      "caption": "实测功能的简短说明",
      "asset_rights": "original",
      "rights_source": "由项目团队在授权测试时录制"
    }
  },
  "voiceover": "voice/narration.wav",
  "music": "assets/original-music.wav",
  "music_rights": "original",
  "cover_second": 4,
  "brand": "ohoo.fyi"
}
```

`voiceover` 与 `music` 可省略；没有配音和音乐时会生成静音 AAC 音轨。`asset_rights` 只能是 `original`、`authorized` 或 `public_domain`，并需填写可审阅的 `rights_source`。程序从分镜复制旁白与证据 ID，核对全部主张均有 verified 证据，计算分镜/映射/录屏源文件哈希，再生成不可误覆盖的清单。路径越界、缺少镜头、素材权利或证据时拒绝生成。只有人工完成素材映射后才运行：

```powershell
python -m github_content render projects\owner-repository projects\owner-repository\storyboard\render-manifest.json
python -m github_content qa-check projects\owner-repository\renders\final.mp4 --project-dir projects\owner-repository
```

旁白文案保存为 UTF-8 文本后，`tts` 默认走本地 Piper。可在 PowerShell 配置本地安装与模型路径：

```powershell
$env:GITHUB_CONTENT_PIPER_PYTHON = 'D:\CodexData\CodexDownloads\github-content-piper\Scripts\python.exe'
$env:GITHUB_CONTENT_PIPER_MODEL = 'D:\CodexData\CodexDownloads\piper\zh_CN-chaowen-medium\zh_CN-chaowen-medium.onnx'
$env:GITHUB_CONTENT_PIPER_EXTRA_MODELS = 'D:\CodexData\CodexDownloads\piper\extra'
$env:GITHUB_CONTENT_PIPER_DATA = 'D:\CodexData\CodexDownloads\piper\data'
python -m github_content tts projects\owner-repository scripts\narration.txt voice\narration.wav
```

中文语音还需要 `piper-tts[zh]` 可选依赖、`.onnx.json` 配置文件和同目录的 `MODEL_CARD`。Piper 语音许可需同时核对训练数据与基础模型；项目保存模型及 MODEL_CARD 哈希、许可来源和资源消耗。默认不下载模型到项目目录。Windows SAPI 仍可显式使用 `--provider sapi`，但要单独确认语音输出权利。

也可以接入已准备好的本地 MeloTTS 中文模型。命令强制离线运行，不会自动下载模型；Python、源码、HF 缓存、模型配置和权重必须事先存在。模型缓存和下载应放到 `D:\CodexData\CodexDownloads`，而不是项目目录：

```powershell
python -m github_content tts projects\owner-repository scripts\narration.txt voice\narration.wav `
  --provider melo `
  --python-executable D:\CodexData\CodexDownloads\github-content-melo\Scripts\python.exe `
  --source-dir D:\CodexData\CodexDownloads\MeloTTS-source `
  --hf-home D:\CodexData\CodexDownloads\melo\hf-home `
  --config D:\CodexData\CodexDownloads\melo\hf-home\hub\models--myshell-ai--MeloTTS-Chinese\snapshots\<revision>\config.json `
  --checkpoint D:\CodexData\CodexDownloads\melo\hf-home\hub\models--myshell-ai--MeloTTS-Chinese\snapshots\<revision>\checkpoint.pth `
  --speed 0.9
```

Melo 权重的模型卡声明 MIT，但没有披露中文训练语音的数据来源和说话人权利；在商业使用前须完成单独的权利核查。当前主机使用针对中文单语路径调整过的本地源码；中文与英文混合发音尚未验证，因为所需 NLTK 英语资源的下载请求被本机网络路径策略拦截。Melo CLI 会记录模型哈希、耗时和本地离线状态，不会把生成音频或项目文件发送到模型服务。

本机可用 Whisper.cpp 通过 FFmpeg 做本地旁白转录，并以字符错误率提示字幕/语音需要复核的段落：

```powershell
python -m github_content audio-audit projects\owner-repository renders\final.mp4 D:\CodexData\CodexDownloads\whisper\ggml-small.bin qa\audio-final.json --language zh --expected-text-file scripts\narration.txt
python -m github_content subtitle-audit projects\owner-repository subtitles\final.srt qa\audio-final.json qa\subtitle-final.json
```

该命令需要带 `whisper` audio filter 的 FFmpeg build。模型和语音全程在本地处理；ASR 仅用于发现疑似差异，不能替代人工听审或自动改写已验证文案。交付包可通过 `--speech-qa qa\audio-final.json` 关联音频检查结果；高错误率会保留为人工复核要求。

`subtitle-audit` 会将最终字幕与带时间戳的 Whisper 转录比较，检查 SRT 时间顺序、重叠、空字幕和对白时间覆盖，并记录字幕及语音 QA 输入哈希。通过自动检查仍不代表字幕与画面同步或听感正确。若交付包带有 `--speech-qa`，还必须提供对应的 `--subtitle-qa`；报告哈希必须匹配实际交付字幕及语音审计文件。

Windows 主机录屏使用 FFmpeg `gdigrab`，输出必须保存在项目目录内，并且在安全审查阶段通过后才允许启动：

```powershell
python -m github_content record projects\owner-repository capture\take-01.mkv --seconds 60 --fps 60
```

录制前应在已批准的隔离测试桌面打开软件并清理通知、账号和个人信息；该命令只录屏，不负责启动或隔离软件。

通用 FFmpeg 渲染器会输出竖屏 MP4、SRT、封面和技术质检 JSON；音乐必须标记原创或已授权。`qa-check` 另按场景变化抽取并哈希关键帧，若没有超过阈值的切换则退回每 5 秒抽样，按视频哈希缓存复用。它检查编码、尺寸、帧率、时长、黑帧/冻结片段和可供人工复核的画面变化；不能自动确认画面是否真实、字幕是否与画面同步或隐私是否暴露，这些仍需独立人工审核。

## 当前自动化范围

- 已实现：GitHub 证据采集、知识主张结构与证据引用检查、阶段持久化、质量门、人工任务、Codex CLI Provider、Piper 与 SAPI TTS Provider、FFmpeg 渲染/技术质检、Whisper.cpp 本地语音审计。
- 已有可复用的视频成片脚本：`MateEngine-Content/automation/workflow.py` 与 `qa.py`，它们是项目定制脚本；新流程尚未自动将结构化分镜映射成通用录制及剪辑操作。
- 已实现但未在真实隔离环境端到端验证：通过远程 Playwright 服务做网页截图探索、主机 allowlist 和动作日志；其浏览器进程必须由用户预先配置在隔离 VM 中。
- 尚未完成：自动部署 GitHub 项目、Windows VM/UFO、OBS WebSocket、ADB/手机录屏、自动网页正式录屏、完整多模态审核与跨平台发布适配。接口和质量门虽已预留，但不能被当作已验证执行器；本地录屏仅采集已由人打开的桌面。
- GitHub 公开 API 的内容只代表研究输入。README、Issue、Discussion 和源码样本不是运行验证；未验证主张不得进入事实性旁白。
- 端到端验证已使用 Codex Plus、本地 MeloTTS、Whisper.cpp 和 FFmpeg 从既有实测素材生成 45 秒短片；当前候选旁白的字符错误率为 9.02%（11/122，低于 12% 提示阈值，但仍须人工听审和字幕同步检查）。完整资源、模型哈希及许可审核保存在 `MateEngine-Content/reports/production-test-20261212.json` 等报告中。音频版权、人工听审和重复镜头剪辑仍须审核，因此交付包保持人工发布审批待定。

## 零额外 AI 费用及验收边界

第一阶段默认仅调用用户已登录的 Codex CLI 订阅；不会因为额度受限而切换到付费 API。MeloTTS、Piper、Whisper.cpp 和 FFmpeg 在本机运行，模型与工具不随软件分发。账本统计已记录的调用次数、运行时间、可用 token 和已知 API 费用；Plus 额度与本机电力/CPU 没有可核实的边际价格，且 SQLite 账本启用前的基线调用只在独立报告中记录，因此不能把当前项目账本当作完整历史成本。各模型权重、语音数据、渲染器及编码器的商业权利须按具体版本分别核验；目前 Melo 中文语音训练数据/说话人权利尚未确认，FFmpeg 本机 GPL 构建及 libx264 专利义务也未纳入软件包，商业发布前需完成法律与权利审核。

本次视频仅复用已经录制的 Mate Engine 素材，没有在不可信环境以外重新运行目标软件。真实独立 QA、人工听审、商业语音权利确认和最终发布批准仍为开放事项。未验证 Windows 虚拟机/隔离执行、Playwright 远端端到端运行、OBS、ADB、多设备录制、自动剪辑导演、跨平台约束适配和发布表现闭环；这些不应被描述为已完成能力。

## 项目目录

每个项目包含 research、knowledge、safety、validation、positioning、storyboard、capture、assets、voice、scripts、renders、subtitles、covers、qa、delivery、feedback 与 human-tasks。目录均项目级隔离，适合按产物哈希和阶段状态进行局部重跑与审计。
