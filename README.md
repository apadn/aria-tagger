# Aria · 音乐刮削器

一个只做「刮削」的本地音乐标签工具。只保留 **搜 → 选 → 写** 这条主链路，界面采用苹果风设计。

![界面预览](docs/preview.png)

<p align="center">
  <img src="docs/lyrics.png" width="49%" alt="歌词刮削" />
  <img src="docs/settings.png" width="49%" alt="设置：本地模型" />
</p>
<p align="center">
  <img src="docs/ai.png" width="49%" alt="AI 助手" />
  <img src="docs/auto.png" width="49%" alt="自动刮削进度" />
</p>

## 功能

- **目录即曲库**：添加任意目录，递归扫描 15 种音频格式，按「已标记 / 未标记」筛选
- **自动刮削**：一次跑完整个目录，按置信度阈值自动写入，低分的留给你确认
- **手动刮削**：单曲多源搜索，候选按匹配度排序，点一下即写入
- **歌词刮削**：自动抓取 LRC 歌词并内嵌，支持单曲单独抓取
- **标签编辑**：标题 / 艺术家 / 专辑 / 专辑艺术家 / 年份 / 流派 / 曲目 / 碟号 / 歌词
- **封面内嵌**：自动下载并写入封面，支持查看与替换
- **繁简统一**：可选写入前把繁体标题、艺术家转为简体
- **AI 助手**：一句话完成刮削；可接云端模型，也可以接本机 llama.cpp / Ollama

## 快速开始

### 方式一：Docker（推荐）

```bash
# 1. 把音乐放进 ./music（也可以改 docker-compose.yml 里的挂载路径）
mkdir -p music

# 2. 启动
docker compose up -d
# → http://127.0.0.1:8008
```

或者不用 compose：

```bash
docker run -d --name aria-tagger \
  -p 8008:8008 \
  -v "$PWD/data:/data" \
  -v "/path/to/your/music:/music" \
  -e TZ=Asia/Shanghai \
  --add-host host.docker.internal:host-gateway \
  --restart unless-stopped \
  ghcr.io/apadn/aria-tagger:latest
```

镜像为 `linux/amd64`，标签 `ghcr.io/apadn/aria-tagger:latest`。首次启动会在 `/data/demo` 生成 15 首演示曲库，
`/music` 会自动加入左侧目录列表。设置与缓存都在 `/data`，删容器不丢配置。

自己构建：

```bash
docker build --platform linux/amd64 -t ghcr.io/apadn/aria-tagger:latest .
# 国内网络：
docker build --platform linux/amd64 \
  --build-arg BASE_IMAGE=docker.1ms.run/library/python:3.11-slim \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  -t ghcr.io/apadn/aria-tagger:latest .
```

### 方式二：本机运行

```bash
pip install -r requirements.txt
python seed.py      # 可选：生成演示曲库
python server.py    # → http://127.0.0.1:8008
```

Windows 双击 `start.bat`，macOS / Linux 用 `./start.sh`。

## 歌词刮削

- 刮削时勾选「写入歌词」，写入的是标准 LRC（带时间轴），存在 `USLT`（MP3/WAV）/ `LYRICS`（FLAC/OGG）/ `©lyr`（M4A）里
- 单个文件可以在右侧检查器点「抓取歌词」单独补，抓到后立即写入并回显
- 取词顺序：**候选自带的歌曲 ID 直取 → 网易云 / 酷我关键词搜索 → lrclib（海外曲库）**
- 搜索命中低于 62 分宁可不写，避免把翻唱、伴奏的歌词写进去
- 「纯音乐，请欣赏」这类占位内容会被识别并跳过

## 刮削是怎么打分的

候选来自多个源，统一结构后按要素加权。**缺失字段不参与分母**——文件没有艺术家标签时，只要标题对得上就有机会达标，不会被「无 artist」把上限压到 60 分永远卡在待确认。

| 维度 | 权重 | 说明 |
| --- | --- | --- |
| 标题相似度 | 78 × 0.6 | 去括号、去 feat./live/remix 后比对；伴奏 / 片段 / 清唱等同名版本 −30 |
| 艺术家相似度 | 78 × 0.4 | 繁简统一后再比对；`A;B`、`A feat. B` 这类多歌手命中任一位即算对上；无艺术家标签时权重全部给标题 |
| 专辑相似度 | 18 | 明显不符额外 −6；只有目录名（弱线索）时给中间分不拉低 |
| 时长 | ±10 | 差 3 秒内满分，超过 45 秒扣分；只靠标题时时长是唯一独立证据，不符扣得更狠 |

标题与艺术家双精确再加 4 分。默认阈值 85：高于阈值自动写入，低于阈值只提示。

文件名里的 `歌手 - 歌名`、`歌名 - 歌手` 都能识别，只用一个短横线的 `郑秀文-越吻越伤心` 也拆得开；方向不确定时反序组合一起参与打分。

任务栏完成后可以展开，逐条看到「哪首没写入、为什么」（置信度多少、低在哪个字段、打不开的原因）。没配置模型时会直接写明「未配置模型，需人工确认」，不会只留一个数字。

只靠标题匹配时额外加一道**多源互证**：两个以上源给出相同的「标题 + 艺术家」，或标题完全一致且时长差在 10 秒内，才允许直接写入，否则压到 84 分交给人工 / 模型复核，避免同名异曲写错。
同一首歌在不同源之间会互补：年份取最早发行年，封面互相补缺。

## 数据源

| 源 | 能力 | 说明 |
| --- | --- | --- |
| 酷我 | 元数据 + 500px 封面 + LRC 歌词 | 中文曲库覆盖最好，默认首选 |
| 网易云 | 元数据 + 封面 + LRC 歌词 | 三个搜索接口依次兜底 |
| iTunes | 元数据 + 600px 封面 + 年份 | 欧美曲库强，华语常缺 |
| MusicBrainz | 元数据 + Cover Art Archive | 需要 User-Agent，限速 1 req/s |

数据源可以在设置里单独关掉。

## AI 助手

按 `⌘K`（Windows 为 `Ctrl+K`）打开。设置里选模型来源，支持：

| 来源 | 默认地址 | Key |
| --- | --- | --- |
| llama.cpp（`llama-server`） | `http://127.0.0.1:8080/v1` | 不需要 |
| Ollama | `http://127.0.0.1:11434/v1` | 不需要 |
| LM Studio | `http://127.0.0.1:1234/v1` | 不需要 |
| OpenAI / DeepSeek / 中转 | 各自地址 | 需要 |

点「测试连接」会读 `/v1/models` 拿模型列表（失败则发一条 ping 对话），顺便把模型名填进去。
本地小模型的输出会被宽松解析：带 markdown、带思考标签、直接说人话都能兜住；
真的没解析出 JSON 时，用它的回复 + 本地规则补齐动作，不会卡住。

模型在自动刮削里只负责「搜索搞不定的那部分」：低于阈值的曲目，由它从候选里挑一首、或者改写关键词重搜；
达标但缺专辑/年份的，由它补一次。**没接模型时这条链路完全不触发**，曲目只会停在待确认——侧栏 AI 卡片会写明
「未配置模型 · 只做搜索」，任务栏也会在完成时说明「未配置模型，需人工确认」，行内被模型定夺的曲目带一个 `AI` 标记。

**Docker 里的坑**：容器内的 `localhost` 指向容器自己。程序会把 `127.0.0.1/localhost` 自动改写成
`host.docker.internal`，但宿主机上的 llama.cpp 仍要监听 `0.0.0.0`：

```bash
llama-server -m qwen2.5-7b-instruct-q4_k_m.gguf --host 0.0.0.0 --port 8080
```

可执行的动作：`auto_scrape` / `scrape_one` / `apply_best` / `fetch_lyrics` / `edit_fields` / `set_options`。
执行前会做参数校验（路径必须存在、字段白名单），不会执行模型编造出来的操作。
不配模型也能用：内置中文规则解析覆盖「全部刮一遍」「只处理未标记」「阈值调到 90」「给这首抓歌词」。

### 已标记的判定

标题 + 艺术家齐全就算已标记，**专辑属于可选字段**：单曲、现场版原本就没有专辑，不会被永远算作未标记。

- 缺专辑的曲目仍按已标记处理，列表状态里挂一行浅灰「缺专辑」
- 「未标记」筛选只保留标题或艺术家缺失的文件；「待补全」指两者只拿到了一个
- 「跳过已标记文件」同样只看标题与艺术家

### AI 兜底与补全

自动刮削时，模型处理两类情况（`core/ai_scrape.py`）：

1. **搜不到候选 / 分数没到阈值**：把文件名、时长与现有标签连同候选列表交给模型，**由模型自己从候选里挑一首**（`pick`），挑中就直接写入——不需要人去候选面板手动点。候选全不对时，它会用修正后的标题 / 艺术家重新搜索，或直接给出判断结果。
2. **匹配成功但缺专辑 / 年份**：只补这两个可选字段。模型判断本来就没有专辑（单曲）时留空，文件按现状保留。

- 挑选候选只要置信度 ≥ 50 就写入；置信度不足则保持「待确认」，任务日志会写明「AI 复核未通过（置信度 xx，原因）」
- 处理过的曲目计入任务栏「AI 选定」
- 补不到的会按文件内容（mtime）记在 `data/reviewed.json`，同一文件不会重复调用模型；替换文件或重新下载后会再试一次
- 模型没配好（云端缺 Key、地址为空）时整段跳过，不产生调用也不写记录
- 默认单次最多处理 30 首，可在设置里关掉「AI 补全缺失信息」

## 目录结构

```
aria-tagger/
├── Dockerfile               # linux/amd64 镜像
├── docker-compose.yml
├── server.py                # FastAPI 路由、设置、SSE 任务流
├── core/
│   ├── tags.py              # 多格式标签读写（ID3 / Vorbis / MP4 / APE / ASF）
│   ├── sources.py           # 四个数据源 + 相似度打分
│   ├── lyrics.py            # 歌词抓取（网易云 / 酷我 / lrclib）
│   ├── scraper.py           # 扫描、匹配、写入、批量任务
│   └── ai.py                # 动作协议、LLM 调用、本地规则解析
├── web/                     # 零构建前端（index.html / styles.css / app.js）
├── data/                    # settings.json + 演示曲库（容器内为 /data）
├── music/                   # 默认音乐挂载目录
└── seed.py                  # 生成演示曲库（含封面）
```

## 支持的格式

mp3 / flac / m4a / mp4 / ogg / opus / wav / aiff / wv / ape / wma / dsf / tta / mpc

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/state` | 读取设置 |
| POST | `/api/settings` | 修改设置 |
| GET | `/api/tracks?path=` | 扫描目录 |
| POST | `/api/match` | 搜索候选 |
| POST | `/api/apply` | 写入候选（可带封面 / 歌词） |
| POST | `/api/auto` | 启动批量刮削任务 |
| GET | `/api/job/{id}/stream` | SSE 进度 |
| GET / POST | `/api/lyrics` | 读内嵌歌词 / 联网抓取（`save=true` 直接写入） |
| POST | `/api/ai/test` | 测试模型接口 |
| POST | `/api/ai/chat` | AI 助手对话（返回动作与执行结果） |

## 已知限制

- 李志等从平台下架的作品可能两个歌词源都搜不到，此时宁可不写
- 酷我不返回发行年份，年份由网易云 / iTunes / MusicBrainz 补，补不到就保持原值
- 音频指纹识别（AcoustID）未接入，文件名毫无规律的曲子需要手动输入关键词
- 写入是本机文件操作，首次使用前请先备份曲库

## 许可证

[MIT](LICENSE)
