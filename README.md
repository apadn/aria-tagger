# Aria · 音乐刮削器

一个只做「刮削」的本地音乐标签工具。参考 [xhongc/music-tag-web](https://github.com/xhongc/music-tag-web) 的产品思路，
去掉播放器、收藏、插件、转码等与刮削无关的模块，只保留 **搜 → 选 → 写** 这条主链路，并用苹果风的界面重做。

**源码**：[Gitea · X/aria-tagger](http://192.168.50.117:36337/X/aria-tagger)　**镜像包下载**：[v1.2.1 Release](http://192.168.50.117:36337/X/aria-tagger/releases/tag/v1.2.1)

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
  xdxy/aria-tagger:latest
```

镜像为 `linux/amd64`，标签 `xdxy/aria-tagger:latest`。首次启动会在 `/data/demo` 生成 15 首演示曲库，
`/music` 会自动加入左侧目录列表。设置与缓存都在 `/data`，删容器不丢配置。

无外网 / 无 Docker Hub 时，从 [发布页](http://192.168.50.117:36337/X/aria-tagger/releases/tag/v1.2.1) 下载
`aria-tagger-1.2.1-linux-amd64.tar.gz` 离线加载（包内含 `latest` 与 `1.2.1` 两个标签）：

```bash
docker load -i aria-tagger-1.2.1-linux-amd64.tar.gz
```

自己构建：

```bash
docker build --platform linux/amd64 -t xdxy/aria-tagger:latest .
# 国内网络：
docker build --platform linux/amd64 \
  --build-arg BASE_IMAGE=docker.1ms.run/library/python:3.11-slim \
  --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
  -t xdxy/aria-tagger:latest .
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

候选来自多个源，统一结构后按四要素加权：

| 维度 | 权重 | 说明 |
| --- | --- | --- |
| 标题相似度 | 42 | 去括号、去 feat./live/remix 后比对 |
| 艺术家相似度 | 28 | 繁简统一后再比对 |
| 专辑相似度 | 18 | 明显不符时额外 −10，压掉同名不同版本 |
| 时长 | 10 | 差 3 秒内满分，超过 45 秒扣分 |

标题与艺术家双精确再加 5 分。默认阈值 85：高于阈值自动写入，低于阈值只提示。
没有专辑标签时，会把父目录名当「弱线索」——匹配得上加分，匹配不上不影响分数。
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

**Docker 里的坑**：容器内的 `localhost` 指向容器自己。程序会把 `127.0.0.1/localhost` 自动改写成
`host.docker.internal`，但宿主机上的 llama.cpp 仍要监听 `0.0.0.0`：

```bash
llama-server -m qwen2.5-7b-instruct-q4_k_m.gguf --host 0.0.0.0 --port 8080
```

可执行的动作：`auto_scrape` / `scrape_one` / `apply_best` / `fetch_lyrics` / `edit_fields` / `set_options`。
执行前会做参数校验（路径必须存在、字段白名单），不会执行模型编造出来的操作。
不配模型也能用：内置中文规则解析覆盖「全部刮一遍」「只处理未标记」「阈值调到 90」「给这首抓歌词」。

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

## 与上游项目的关系

界面、后端、打分逻辑均为独立实现，没有复用上游代码；产品形态参考了 music-tag-web 的
「操作台 + 自动刮削」设计。上游项目使用其自带许可证，本项目同样建议仅作个人自用。
