/* Aria · 音乐刮削器 —— 前端逻辑 */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const enc = encodeURIComponent;
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const SRC_LABEL = { kuwo: "酷我", netease: "网易云", itunes: "iTunes", musicbrainz: "MusicBrainz" };

const AI_PRESETS = {
  llamacpp: { base: "http://127.0.0.1:8080/v1", model: "local-model", key: false, hint: "llama-server 默认监听 8080" },
  ollama: { base: "http://127.0.0.1:11434/v1", model: "qwen2.5:7b", key: false, hint: "ollama serve 默认监听 11434" },
  lmstudio: { base: "http://127.0.0.1:1234/v1", model: "local-model", key: false, hint: "LM Studio 本地服务默认 1234" },
  openai: { base: "https://api.openai.com/v1", model: "gpt-4o-mini", key: true, hint: "官方接口，需要 API Key" },
  deepseek: { base: "https://api.deepseek.com/v1", model: "deepseek-chat", key: true, hint: "DeepSeek 官方接口" },
  custom: { base: "", model: "", key: true, hint: "任意兼容 OpenAI 的端点或中转" },
};

async function req(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let msg = `请求失败 (${res.status})`;
    try { const j = await res.json(); msg = j.detail || msg; } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

const api = {
  state: () => req("/api/state"),
  settings: (patch) => req("/api/settings", { method: "POST", body: JSON.stringify(patch) }),
  tracks: (path) => req(`/api/tracks?path=${enc(path)}&recursive=true`),
  track: (path) => req(`/api/track?path=${enc(path)}`),
  saveTrack: (body) => req("/api/track", { method: "POST", body: JSON.stringify(body) }),
  match: (body) => req("/api/match", { method: "POST", body: JSON.stringify(body) }),
  apply: (body) => req("/api/apply", { method: "POST", body: JSON.stringify(body) }),
  auto: (body) => req("/api/auto", { method: "POST", body: JSON.stringify(body) }),
  ai: (body) => req("/api/ai/chat", { method: "POST", body: JSON.stringify(body) }),
  aiTest: (body) => req("/api/ai/test", { method: "POST", body: JSON.stringify(body) }),
  lyricsGet: (path) => req(`/api/lyrics?path=${enc(path)}`),
  lyrics: (body) => req("/api/lyrics", { method: "POST", body: JSON.stringify(body) }),
};

const state = {
  dir: "",
  tracks: [],
  filter: "all",
  q: "",
  selected: null,
  detail: null,
  candidates: new Map(),
  matching: false,
  settings: null,
  threshold: 85,
  writeCover: true,
  writeLyrics: true,
  skipTagged: false,
  t2sOutput: false,
  autoLimit: 400,
  aiAssist: true,
  aiLimit: 30,
  sources: ["kuwo", "netease", "itunes", "musicbrainz"],
  aiProvider: "openai",
  lyricsInfo: null,
  job: null,
  es: null,
  chat: [],
  busy: false,
  aiPaths: new Set(),
};

/* ------------------------------------------------------------ 视觉工具 */
const GRADS = [
  ["#ff9a62", "#e2673f"], ["#6ea8fe", "#3d63c9"], ["#f5c96b", "#d99a3c"],
  ["#7fd3c4", "#2f8f92"], ["#c39bf0", "#7a4bb8"], ["#b9bcc6", "#767b88"],
  ["#f08fa8", "#b64a67"], ["#9ad07a", "#4f8a4a"],
];

function hashOf(str = "") {
  let h = 0;
  for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) >>> 0;
  return h;
}

function gradOf(track) {
  const g = GRADS[hashOf(track?.album || track?.name || "x") % GRADS.length];
  return `linear-gradient(145deg, ${g[0]}, ${g[1]})`;
}

function initialOf(track) {
  const s = track?.title || track?.name || "♪";
  return esc(s.replace(/^\d+[\s.\-]*/, "").trim().charAt(0).toUpperCase() || "♪");
}

/** 生成封面（有内嵌封面加载图片，失败或没有则用渐变底） */
function coverHTML(track, cls = "thumb") {
  const ph = `<div class="thumb-ph" style="background:${gradOf(track)};position:${track.has_cover ? "absolute" : "static"};inset:0;width:100%;height:100%;border-radius:inherit">${initialOf(track)}</div>`;
  const img = track.has_cover
    ? `<img class="${cls}" src="/api/cover?path=${enc(track.path)}&v=${track.mtime}" style="position:absolute;inset:0;width:100%;height:100%" onerror="this.remove()" loading="lazy" />`
    : "";
  return `<div style="position:relative;width:100%;height:100%;border-radius:inherit;overflow:hidden">${ph}${img}</div>`;
}

function fmtDur(sec) {
  if (!sec) return "—";
  const m = Math.floor(sec / 60), s = sec % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

function fmtSize(bytes) {
  if (!bytes) return "";
  return bytes > 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`;
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => {
    el.style.transition = "opacity .3s, transform .3s";
    el.style.opacity = "0";
    el.style.transform = "translateY(-6px)";
    setTimeout(() => el.remove(), 320);
  }, 2400);
}

/* ------------------------------------------------------------ 目录 */
function renderRoots() {
  const roots = state.settings?.roots || [];
  $("#roots").innerHTML = roots.map((r) => `
    <button class="root ${r.path === state.dir ? "active" : ""}" data-path="${esc(r.path)}">
      <svg><use href="#i-folder"/></svg>
      <span class="name" title="${esc(r.path)}">${esc(r.name)}</span>
    </button>`).join("") || `<div style="font-size:11px;color:var(--muted);padding:4px 9px">还没有目录，点击 + 添加</div>`;

  $$("#roots .root").forEach((btn) => btn.addEventListener("click", () => {
    loadDir(btn.dataset.path);
  }));
}

async function loadDir(path) {
  if (!path) return;
  state.dir = path;
  state.selected = null;
  state.detail = null;
  state.candidates.clear();
  const name = path.replace(/[\\/]+$/, "").split(/[\\/]/).pop();
  $("#dirName").textContent = name || path;
  $("#dirPath").textContent = path;
  renderRoots();
  renderInspector();
  $("#rows").innerHTML = "";
  $("#listEmpty").innerHTML = `<div class="empty-state"><div class="spinner" style="margin:0 auto 10px"></div><div class="t">正在扫描…</div></div>`;
  try {
    const data = await api.tracks(path);
    state.tracks = data.tracks || [];
    renderTracks();
  } catch (e) {
    $("#listEmpty").innerHTML = `<div class="empty-state"><div class="t">读取失败</div><div class="s">${esc(e.message)}</div></div>`;
  }
}

/* ------------------------------------------------------------ 表格 */
function filteredTracks() {
  const q = state.q.trim().toLowerCase();
  return state.tracks.filter((t) => {
    // 标题 + 艺术家齐全即视为已标记；专辑属于可选字段，缺失不算未标记
    const tagged = !!(t.title && t.artist);
    if (state.filter === "raw" && tagged) return false;
    if (state.filter === "tagged" && !tagged) return false;
    if (!q) return true;
    return [t.name, t.title, t.artist, t.album].join(" ").toLowerCase().includes(q);
  });
}

function syncAiCard() {
  const el = $("#aiState");
  if (!el) return;
  const s = state.settings || {};
  const ready = !!s.ai_ready;
  const preset = AI_PRESETS[state.aiProvider] || {};
  const local = preset && !preset.key;
  el.className = "ai-state" + (ready ? " on" : " warn");
  const label = el.querySelector("span");
  if (label) {
    label.textContent = ready
      ? (local ? "本地模型已接入 · 参与定夺" : "模型已接入 · 参与定夺")
      : (state.aiAssist ? "未配置模型 · 只做搜索" : "AI 参与已关闭");
  }
}

function statusBadge(t) {
  if (t.error) return `<span class="badge err" title="${esc(t.error)}"><i></i>读取失败</span>`;
  const ai = state.aiPaths.has(t.path) ? `<span class="ai-tag" title="这一首是模型从候选里定夺的">AI</span>` : "";
  if (t.title && t.artist) {
    const miss = !t.album ? `<span class="miss">缺专辑</span>` : "";
    return `<span class="status-cell"><span class="badge ok"><i></i>已标记</span>${miss}${ai}</span>`;
  }
  if (t.title || t.artist) return `<span class="badge warn"><i></i>待补全</span>`;
  return `<span class="badge raw"><i></i>未标记</span>`;
}

function renderTracks() {
  const all = state.tracks;
  const tagged = all.filter((t) => t.title && t.artist).length;
  $("#nAll").textContent = all.length;
  $("#nRaw").textContent = all.length - tagged;
  $("#nTagged").textContent = tagged;

  const list = filteredTracks();
  $("#rows").innerHTML = list.map((t) => `
    <tr data-path="${esc(t.path)}" class="${t.path === state.selected ? "sel" : ""}">
      <td><div style="width:34px;height:34px;border-radius:6px;overflow:hidden">${coverHTML(t)}</div></td>
      <td class="cell-name">
        <span class="fn" title="${esc(t.name)}">${esc(t.name)}</span>
        <span class="sub">${esc(t.ext.toUpperCase())} · ${fmtSize(t.size)}${t.bitrate ? ` · ${t.bitrate}kbps` : ""}${t.has_lyrics ? ' · <b class="ly-mark">词</b>' : ""}</span>
      </td>
      <td class="cell-title" title="${esc(t.title)}">${esc(t.title) || '<span style="color:var(--muted)">—</span>'}</td>
      <td class="cell-dim" title="${esc(t.artist)}">${esc(t.artist) || "—"}</td>
      <td class="cell-dim" title="${esc(t.album)}">${esc(t.album) || "—"}</td>
      <td class="cell-num">${esc(t.year) || "—"}</td>
      <td class="cell-num">${fmtDur(t.duration)}</td>
      <td>${statusBadge(t)}</td>
      <td>
        <div class="row-actions">
          <button class="mini-btn" data-act="scrape" title="重新匹配"><svg><use href="#i-wand"/></svg></button>
          <button class="mini-btn" data-act="open" title="查看详情"><svg><use href="#i-chevron"/></svg></button>
        </div>
      </td>
    </tr>`).join("");

  $("#tableWrap").querySelector("table").style.display = list.length ? "" : "none";
  $("#listEmpty").innerHTML = list.length ? "" : (all.length
    ? `<div class="empty-state"><svg><use href="#i-search"/></svg><div class="t">没有符合条件的文件</div><div class="s">换个筛选条件或清空搜索</div></div>`
    : `<div class="empty-state"><svg><use href="#i-music"/></svg><div class="t">这个目录里没有音频文件</div><div class="s">支持 mp3 / flac / m4a / wav / aiff / ape / dsf 等格式<br/>试试添加其它目录</div></div>`);

  $$("#rows tr").forEach((tr) => {
    tr.addEventListener("click", (e) => {
      const act = e.target.closest("[data-act]");
      selectTrack(tr.dataset.path, act ? act.dataset.act : "open");
    });
  });
}

/* ------------------------------------------------------------ 检查器 */
function renderInspector() {
  const box = $("#inspector");
  if (!state.selected || !state.detail) {
    box.className = "inspector empty";
    box.innerHTML = `<div class="empty-state"><svg><use href="#i-disc"/></svg>
      <div class="t">选择左侧文件</div>
      <div class="s">查看标签、搜索候选、一键写入</div></div>`;
    return;
  }
  const d = state.detail;
  box.className = "inspector";
  box.innerHTML = `
    <div class="insp-head">
      <span class="t">标签检查器</span>
      <div style="display:flex;gap:2px">
        <button class="mini-btn" id="inspRematch" title="重新匹配"><svg><use href="#i-refresh"/></svg></button>
      </div>
    </div>
    <div class="insp-body">
      <div class="cover-block">
        <div style="width:96px;height:96px;border-radius:10px;overflow:hidden;flex:none;box-shadow:0 6px 18px rgba(0,0,0,.16)">
          ${coverHTML(d)}
        </div>
        <div class="cover-meta">
          <div class="ct">${esc(d.title || d.name)}</div>
          <div class="cs">${esc(d.artist || "未知艺术家")}${d.album ? " · " + esc(d.album) : ""}</div>
          <div class="cf">${esc(d.ext.toUpperCase())}${d.bitrate ? " · " + d.bitrate + "kbps" : ""}${d.lossless ? " · 无损" : ""} · ${fmtDur(d.duration)}</div>
          <div style="margin-top:4px">${statusBadge(d)}</div>
        </div>
      </div>

      <div class="field"><label>标题</label><input id="f-title" value="${esc(d.title)}" placeholder="歌曲标题" /></div>
      <div class="field"><label>艺术家</label><input id="f-artist" value="${esc(d.artist)}" placeholder="艺术家" /></div>
      <div class="field"><label>专辑</label><input id="f-album" value="${esc(d.album)}" placeholder="专辑名" /></div>
      <div class="field"><label>专辑艺术家</label><input id="f-albumartist" value="${esc(d.albumartist)}" placeholder="专辑艺术家" /></div>
      <div class="field-pair">
        <div class="field"><label>年份</label><input id="f-year" value="${esc(d.year)}" /></div>
        <div class="field"><label>流派</label><input id="f-genre" value="${esc(d.genre)}" /></div>
      </div>
      <div class="field-pair">
        <div class="field"><label>曲目</label><input id="f-track" value="${esc(d.track)}" /></div>
        <div class="field"><label>碟号</label><input id="f-disc" value="${esc(d.disc)}" /></div>
      </div>
      <div class="field">
        <div class="field-head">
          <label>歌词 ${d.has_lyrics ? '<span style="color:var(--green)">· 已内嵌</span>' : ""}</label>
          <button class="link-btn" id="inspLyrics">抓取歌词</button>
        </div>
        <textarea id="f-lyrics" style="min-height:120px" placeholder="留空则保留原歌词；也可以直接粘贴 LRC"></textarea>
        <div class="field-tip" id="lyricsTip"></div>
      </div>

      <div class="section-title">
        <span>匹配候选</span>
        <button class="btn" id="inspSearch"><svg><use href="#i-search"/></svg>搜索</button>
      </div>
      <div id="candList">${candListHTML()}</div>
    </div>
    <div class="insp-foot">
      <button class="btn primary" id="inspSave" style="flex:1;justify-content:center"><svg><use href="#i-save"/></svg>保存更改</button>
      <button class="btn" id="inspAuto" title="按当前标签重新刮削"><svg><use href="#i-wand"/></svg></button>
    </div>`;

  $$("#inspector input, #inspector textarea").forEach((el) => {
    el.addEventListener("input", () => { el.dataset.dirty = "1"; });
  });
  $("#inspSave").addEventListener("click", saveFields);
  $("#inspRematch").addEventListener("click", () => loadCandidates(state.selected, true));
  $("#inspSearch").addEventListener("click", () => loadCandidates(state.selected, true));
  $("#inspAuto").addEventListener("click", () => scrapeOne(state.selected));
  $("#inspLyrics").addEventListener("click", () => fetchLyrics(state.selected));
  bindCandidates();
  loadLyrics(state.selected);
}

function candListHTML() {
  const key = state.selected;
  const cands = state.candidates.get(key);
  if (state.matching) {
    return `<div class="skel"></div><div class="skel"></div><div class="skel"></div>`;
  }
  if (!cands) {
    return `<div style="font-size:11.5px;color:var(--muted);line-height:1.6;padding:2px 2px 6px">
      点击「搜索」按当前标签或文件名匹配元数据</div>`;
  }
  if (!cands.length) {
    return `<div style="font-size:11.5px;color:var(--muted);padding:6px 2px">没有找到匹配结果，可以手动填写字段后保存。</div>`;
  }
  return cands.slice(0, 6).map((c, i) => {
    const cls = c.score >= 85 ? "" : c.score >= 65 ? "mid" : "low";
    return `<div class="cand" data-idx="${i}">
      <div style="width:38px;height:38px;border-radius:6px;overflow:hidden;flex:none">
        ${c.cover_url ? `<img src="/api/cover-proxy?url=${enc(c.cover_url)}" style="width:100%;height:100%;object-fit:cover" onerror="this.remove()" />` : ""}
      </div>
      <div class="cand-main">
        <div class="t1">${esc(c.title)}</div>
        <div class="t2">${esc(c.artist)}${c.album ? " · " + esc(c.album) : ""}${c.year ? " · " + esc(c.year) : ""}</div>
      </div>
      <div style="text-align:right;flex:none">
        <div class="score ${cls}"><span class="bar"><i style="width:${c.score}%"></i></span>${c.score}</div>
        <div class="src-chip" style="margin-top:3px">${SRC_LABEL[c.source] || c.source}</div>
      </div>
    </div>`;
  }).join("");
}

function bindCandidates() {
  $$("#candList .cand").forEach((el) => {
    el.addEventListener("click", () => applyCandidate(state.selected, +el.dataset.idx));
  });
}

/* ------------------------------------------------------------ 歌词 */
async function loadLyrics(path) {
  if (!path) return;
  try {
    const res = await api.lyricsGet(path);
    if (state.selected !== path) return;
    const ta = $("#f-lyrics");
    if (!ta) return;
    ta.value = res.lyrics || "";
    state.lyricsInfo = { source: res.source, length: res.length, synced: res.synced };
    renderLyricsTip();
  } catch (_) {
    /* 读取歌词失败不影响标签编辑 */
  }
}

function renderLyricsTip(text) {
  const el = $("#lyricsTip");
  if (!el) return;
  if (text) { el.textContent = text; return; }
  const info = state.lyricsInfo || {};
  el.textContent = info.length
    ? `${info.synced ? "逐行 LRC" : "纯文本"} · ${info.length} 字 · 已内嵌`
    : "还没有歌词。点「抓取歌词」按当前标签去网易云 / 酷我检索并写入。";
}

function markLyricsLabel() {
  const field = $("#f-lyrics")?.closest(".field");
  const label = field?.querySelector("label");
  if (label) label.innerHTML = '歌词 <span style="color:var(--green)">· 已内嵌</span>';
}

async function fetchLyrics(path) {
  if (!path) { toast("先选择文件", "err"); return; }
  const btn = $("#inspLyrics");
  if (btn) { btn.disabled = true; btn.textContent = "抓取中…"; }
  renderLyricsTip("正在检索歌词…");
  try {
    const cand = (state.candidates.get(path) || [])[0] || null;
    const res = await api.lyrics({ path, candidate: cand, save: true });
    if (!res.lyrics) {
      renderLyricsTip("没有找到歌词，可以手动粘贴后保存。");
      toast("没有找到这首歌的歌词", "err");
      return;
    }
    const ta = $("#f-lyrics");
    if (ta) ta.value = res.lyrics;
    state.lyricsInfo = { source: res.source, length: res.lyrics.length, synced: res.synced };
    renderLyricsTip(`${res.source_label || res.source}${res.synced ? " · 逐行" : " · 纯文本"} · ${res.lyrics.length} 字 · 已写入`);
    if (res.track) {
      state.detail = res.track;
      updateTrack(res.track);
      markLyricsLabel();
    }
    toast(`歌词已写入（${res.source_label || res.source}）`);
  } catch (e) {
    renderLyricsTip("");
    toast(e.message, "err");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "抓取歌词"; }
  }
}

async function selectTrack(path, act = "open") {
  state.selected = path;
  $$("#rows tr").forEach((tr) => tr.classList.toggle("sel", tr.dataset.path === path));
  try {
    state.detail = await api.track(path);
  } catch (e) {
    toast(e.message, "err");
    return;
  }
  renderInspector();
  if (act === "scrape") {
    scrapeOne(path);
  } else if (!state.candidates.has(path)) {
    loadCandidates(path);
  }
}

/* ------------------------------------------------------------ 匹配与写入 */
async function loadCandidates(path, force = false) {
  if (!path) return;
  if (state.candidates.has(path) && !force) return;
  state.matching = true;
  if (path === state.selected) {
    $("#candList").innerHTML = candListHTML();
  }
  try {
    const res = await api.match({ path });
    state.candidates.set(path, res.candidates || []);
  } catch (e) {
    state.candidates.set(path, []);
    toast(e.message, "err");
  } finally {
    state.matching = false;
    if (path === state.selected && state.detail) {
      const el = $("#candList");
      if (el) { el.innerHTML = candListHTML(); bindCandidates(); }
    }
  }
}

async function scrapeOne(path) {
  toast("正在搜索候选…");
  state.candidates.delete(path);
  await loadCandidates(path, true);
  const cands = state.candidates.get(path) || [];
  if (!cands.length) {
    toast("没有找到匹配结果", "err");
    return;
  }
  if (cands[0].score >= state.threshold) {
    await applyCandidate(path, 0, true);
  } else {
    toast(`最高置信度 ${cands[0].score}，请在右侧确认候选`);
  }
}

async function applyCandidate(path, idx, silent = false) {
  const cands = state.candidates.get(path) || [];
  const cand = cands[idx];
  if (!path || !cand) return;
  try {
    const info = await api.apply({
      path, candidate: cand,
      write_cover: state.writeCover, write_lyrics: state.writeLyrics,
    });
    updateTrack(info);
    if (path === state.selected) {
      state.detail = info;
      renderInspector();
    }
    toast(silent ? `已写入「${cand.title}」` : `已应用 ${SRC_LABEL[cand.source] || cand.source} 的元数据`);
  } catch (e) {
    toast(e.message, "err");
  }
}

function updateTrack(info) {
  const i = state.tracks.findIndex((t) => t.path === info.path);
  if (i >= 0) state.tracks[i] = { ...state.tracks[i], ...info };
  renderTracks();
}

async function saveFields() {
  const d = state.detail;
  if (!d) return;
  const body = {
    path: d.path,
    fields: {
      title: $("#f-title").value.trim(),
      artist: $("#f-artist").value.trim(),
      album: $("#f-album").value.trim(),
      albumartist: $("#f-albumartist").value.trim(),
      year: $("#f-year").value.trim(),
      genre: $("#f-genre").value.trim(),
      track: $("#f-track").value.trim(),
      disc: $("#f-disc").value.trim(),
    },
  };
  const lyrics = $("#f-lyrics").value;
  if (lyrics.trim()) body.lyrics = lyrics;
  else if (d.has_lyrics) body.lyrics = "";  // 手动清空 → 移除内嵌歌词
  if (!body.fields.title && !body.fields.artist) {
    toast("标题和艺术家不能同时为空", "err");
    return;
  }
  try {
    const info = await api.saveTrack(body);
    state.detail = info;
    updateTrack(info);
    renderInspector();
    toast("标签已保存");
  } catch (e) {
    toast(e.message, "err");
  }
}

/* ------------------------------------------------------------ 自动刮削 */
async function runAuto(scope = "all") {
  if (!state.dir) { toast("先选择一个目录", "err"); return; }
  if (scope === "selected" && !state.selected) { toast("先选择文件", "err"); return; }
  if (!(state.settings && state.settings.ai_ready)) {
    toast(state.aiAssist
      ? "未配置模型：低于阈值的曲目只会留作待确认"
      : "AI 参与已关闭：低于阈值的曲目只会留作待确认", "warn");
  }
  const body = {
    dir: state.dir,
    scope,
    paths: scope === "selected" ? [state.selected] : [],
    threshold: state.threshold,
    write_cover: state.writeCover,
    write_lyrics: state.writeLyrics,
    skip_tagged: scope === "selected" ? false : state.skipTagged,
    limit: state.autoLimit,
    ai_assist: state.aiAssist,
    ai_limit: state.aiLimit,
  };
  try {
    const job = await api.auto(body);
    showJob(job);
    streamJob(job.id);
  } catch (e) {
    toast(e.message, "err");
  }
}

function showJob(job) {
  const bar = $("#jobbar");
  bar.classList.add("show");
  bar.classList.remove("done");
  $("#jobTitle").textContent = "正在刮削…";
  updateJob(job);
}

function applyJobItems(job) {
  let changed = false;
  for (const item of job.items || []) {
    if (item.state !== "matched") continue;
    if (item.ai) {
      state.aiPaths.add(item.path);
      changed = true;
    }
    const t = state.tracks.find((x) => x.path === item.path);
    if (!t) continue;
    if (t.title !== item.title || t.album !== item.album) changed = true;
    t.title = item.title || t.title;
    t.artist = item.artist || t.artist;
    t.album = item.album || t.album;
  }
  if (changed) {
    const keep = state.selected;
    renderTracks();
    if (keep) $$("#rows tr").forEach((tr) => tr.classList.toggle("sel", tr.dataset.path === keep));
  }
}

function renderJobList(job) {
  const box = $("#jobList");
  if (!box) return;
  const bad = (job.items || []).filter((i) => i.state === "review" || i.state === "failed");
  if (!bad.length) {
    box.innerHTML = `<div class="jlh">没有需要处理的记录</div>`;
    return;
  }
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"]/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const rows = bad.slice(-30).reverse().map((i) => {
    const why = i.reason || (i.state === "failed" ? "未找到候选" : "低于阈值");
    return `<div class="jl ${i.state}"><span class="nm" title="${esc(i.name)}">${esc(i.name)}</span>`
      + `<span class="rs">${esc(why)}</span></div>`;
  }).join("");
  const head = job.status === "running" ? "处理中，暂未写入的记录" : "未写入的记录";
  box.innerHTML = `<div class="jlh">${head}（${bad.length}）</div>${rows}`;
}

function updateJob(job) {
  state.job = job;
  applyJobItems(job);
  const pct = job.total ? Math.min(100, Math.round((job.done / job.total) * 100)) : 0;
  $("#jobBar").style.width = `${pct}%`;
  $("#jobCount").textContent = `${job.done} / ${job.total}`;
  $("#jobMatched").textContent = job.matched;
  $("#jobAi").textContent = job.ai_fixed || 0;
  $("#jobLyrics").textContent = job.lyrics || 0;
  $("#jobReview").textContent = job.review;
  $("#jobSkipped").textContent = job.skipped || 0;
  $("#jobFailed").textContent = job.failed;
  renderJobList(job);
  if (job.status !== "running") {
    $("#jobbar").classList.add("done");
    const bits = [];
    if (job.matched) bits.push(`写入 ${job.matched} 首`);
    if (job.ai_fixed) bits.push(`其中 AI 选定 ${job.ai_fixed} 首`);
    if (job.review) bits.push(`待确认 ${job.review} 首`);
    if (job.failed) bits.push(`失败 ${job.failed} 首`);
    let title = bits.length ? `刮削完成 · ${bits.join(" · ")}` : "刮削完成";
    // 说清楚模型到底有没有参与：没配置、调用过但没通过、还是根本没走到
    const calls = job.ai_calls || 0;
    if (job.review || job.failed) {
      if (!job.ai_ready) title += "（未配置模型，需人工确认）";
      else if (calls) title += `（模型复核 ${calls} 首未通过）`;
    }
    $("#jobTitle").textContent = title;
    const hasBad = job.review || job.failed;
    const btn = $("#jobDetail");
    if (btn) {
      btn.style.display = hasBad ? "" : "none";
      if (hasBad) btn.classList.add("on"), $("#jobList").classList.add("show");
    }
  }
}

function streamJob(id) {
  if (state.es) state.es.close();
  const es = new EventSource(`/api/job/${id}/stream`);
  state.es = es;
  es.onmessage = (ev) => {
    const job = JSON.parse(ev.data);
    updateJob(job);
    if (job.status !== "running") {
      es.close();
      state.es = null;
      setTimeout(() => { $("#jobbar").classList.remove("show"); }, 4200);
      loadDir(state.dir);
    }
  };
  es.onerror = () => { es.close(); state.es = null; };
}

/* ------------------------------------------------------------ 设置 */
function aiStatusText() {
  const p = AI_PRESETS[state.aiProvider];
  if (p && !p.key) return "本地模型";
  return state.settings?.ai_key_set ? "已连接模型" : "本地规则";
}

function syncAiProviderUI(fillDefaults = false) {
  const p = AI_PRESETS[state.aiProvider] || AI_PRESETS.custom;
  $("#aiProvider").value = state.aiProvider;
  const base = $("#aiBase");
  const model = $("#aiModel");
  if (fillDefaults) {
    if (!base.value) base.value = p.base;
    if (!model.value) model.value = p.model;
  }
  base.placeholder = p.base || "https://api.openai.com/v1";
  model.placeholder = p.model || "gpt-4o-mini";
  $("#aiBaseHint").textContent = p.hint;
  $("#aiKey").disabled = !p.key;
  $("#aiKeyRow").style.opacity = p.key ? "1" : "0.5";
  $("#aiKeyHint").textContent = p.key ? "留空则使用本地规则解析" : "本地模型不需要填写";
  const saved = state.settings?.ai_key_set;
  $("#aiKey").placeholder = !p.key ? "本地模型无需 Key"
    : saved ? `已保存 ${state.settings.ai_key_hint}（留空则不修改）` : "sk-…";
}

function openSettings() {
  const s = state.settings || {};
  $("#thRange").value = state.threshold;
  $("#thVal").textContent = state.threshold;
  $("#swCover").classList.toggle("on", state.writeCover);
  $("#swLyrics").classList.toggle("on", state.writeLyrics);
  $("#swSkip").classList.toggle("on", state.skipTagged);
  $("#swT2S").classList.toggle("on", state.t2sOutput);
  $("#swAi").classList.toggle("on", state.aiAssist);
  $("#autoLimit").value = state.autoLimit;
  $("#aiBase").value = s.ai_base_url || "";
  $("#aiModel").value = s.ai_model || "";
  $("#aiKey").value = "";
  $("#aiDockerHint").style.display = s.in_docker ? "" : "none";
  $("#aiTestMsg").textContent = "先测一下接口是否可用，再保存";
  syncAiProviderUI(true);
  $$("#settings .chk").forEach((el) => el.classList.toggle("on", state.sources.includes(el.dataset.src)));
  renderRootEditor();
  showSheet("settings");
}

function renderRootEditor() {
  const roots = state.settings?.roots || [];
  $("#rootList").innerHTML = roots.map((r, i) => `
    <div class="opt-row">
      <svg width="14" height="14" style="color:var(--blue)"><use href="#i-folder"/></svg>
      <div class="grow">
        <div class="ot">${esc(r.name)}</div>
        <div class="od" style="word-break:break-all">${esc(r.path)}</div>
      </div>
      <button class="mini-btn" data-rm="${i}" title="移除"><svg><use href="#i-close"/></svg></button>
    </div>`).join("") || `<div class="opt-row"><div class="grow"><div class="od">还没有目录</div></div></div>`;
  $$("#rootList [data-rm]").forEach((b) => b.addEventListener("click", () => {
    state.settings.roots.splice(+b.dataset.rm, 1);
    renderRootEditor();
  }));
}

async function saveSettings() {
  const patch = {
    threshold: state.threshold,
    write_cover: state.writeCover,
    write_lyrics: state.writeLyrics,
    sources: state.sources,
    skip_tagged: state.skipTagged,
    t2s_output: state.t2sOutput,
    auto_limit: Math.max(0, +$("#autoLimit").value || 0),
    ai_assist: state.aiAssist,
    ai_provider: state.aiProvider,
    ai_base_url: $("#aiBase").value.trim(),
    ai_model: $("#aiModel").value.trim(),
    roots: state.settings?.roots || [],
    last_dir: state.dir,
  };
  const key = $("#aiKey").value.trim();
  if (key) patch.ai_api_key = key;
  try {
    const s = await api.settings(patch);
    state.settings = s;
    // 当前打开的目录被移除了：清空右侧列表，避免还显示已删除目录的内容
    const dirs = s.roots || [];
    if (state.dir && !dirs.some((r) => r.path === state.dir)) {
      state.dir = "";
      state.tracks = [];
      state.selected = null;
      state.detail = null;
      $("#dirName").textContent = "未选择目录";
      $("#dirPath").textContent = "";
      $("#rows").innerHTML = "";
      $("#listEmpty").innerHTML = `<div class="empty-state"><div class="t">请选择左侧音乐目录</div></div>`;
      renderInspector();
    }
    renderRoots();
    $("#aiStatus").textContent = aiStatusText();
    syncAiCard();
    closeSheets();
    toast("设置已保存");
  } catch (e) {
    toast(e.message, "err");
  }
}

/* ------------------------------------------------------------ AI 助手 */
function openAi() {
  showSheet("ai");
  if (!state.chat.length) {
    pushMsg("ai", "我是 Aria 的刮削助手。可以直接说：把没刮削的都刮一遍、只处理选中的这首歌、阈值调到 90。");
  }
  setTimeout(() => $("#aiText").focus(), 260);
}

function pushMsg(role, text) {
  state.chat.push({ role, text });
  const el = document.createElement("div");
  el.className = `msg ${role === "user" ? "me" : "ai"}`;
  el.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  $("#aiMsgs").appendChild(el);
  $("#aiMsgs").scrollTop = $("#aiMsgs").scrollHeight;
  return el;
}

async function sendAi(text) {
  text = (text || $("#aiText").value).trim();
  if (!text || state.busy) return;
  $("#aiText").value = "";
  $("#aiText").style.height = "auto";
  pushMsg("user", text);

  state.busy = true;
  $("#aiSend").disabled = true;
  const typing = document.createElement("div");
  typing.className = "msg ai";
  typing.innerHTML = `<div class="bubble ai-typing"><i></i><i></i><i></i></div>`;
  $("#aiMsgs").appendChild(typing);
  $("#aiMsgs").scrollTop = $("#aiMsgs").scrollHeight;

  const ctx = {
    dir: state.dir,
    total: state.tracks.length,
    tagged: state.tracks.filter((t) => t.title && t.artist).length,
    untagged: state.tracks.filter((t) => !(t.title && t.artist)).length,
    threshold: state.threshold,
    selected: state.selected,
    selection_meta: state.detail ? {
      title: state.detail.title, artist: state.detail.artist, album: state.detail.album,
    } : null,
    files: state.tracks.slice(0, 12).map((t) => t.name),
  };

  try {
    const history = state.chat.slice(-6).map((m) => ({
      role: m.role === "user" ? "user" : "assistant", content: m.text,
    }));
    const res = await api.ai({ messages: history, ctx });
    typing.remove();
    pushMsg("ai", res.reply);
    await handleAiResult(res, text);
  } catch (e) {
    typing.remove();
    pushMsg("ai", `出错了：${e.message}`);
  } finally {
    state.busy = false;
    $("#aiSend").disabled = false;
  }
}

async function handleAiResult(res, original) {
  const r = res.result || {};
  if (r.job) {
    showJob(r.job);
    streamJob(r.job.id);
    closeSheets();
  } else if (r.candidates) {
    state.candidates.set(r.path, r.candidates);
    if (state.selected !== r.path) await selectTrack(r.path);
    const el = $("#candList");
    if (el) { el.innerHTML = candListHTML(); bindCandidates(); }
  } else if (r.lyrics && r.track) {
    updateTrack(r.track);
    if (state.selected === r.track.path) {
      state.detail = r.track;
      const ta = $("#f-lyrics");
      if (ta) ta.value = r.lyrics;
      state.lyricsInfo = { length: r.lyrics.length, synced: /\[\d{1,2}:\d{2}/.test(r.lyrics) };
      renderLyricsTip(`${r.lyrics_source || "在线歌词"} · ${r.lyrics.length} 字 · 已写入`);
      markLyricsLabel();
    }
    toast("歌词已写入");
  } else if (r.track) {
    updateTrack(r.track);
    if (state.selected === r.track.path) {
      state.detail = r.track;
      renderInspector();
    }
    toast("标签已更新");
  } else if (r.ok === false && r.message) {
    toast(r.message, "err");
  }
  if (res.action?.type === "set_options" && res.action.threshold) {
    state.threshold = res.action.threshold;
    const el = $("#thVal");
    if (el) el.textContent = state.threshold;
    toast(`阈值已调整为 ${state.threshold}`);
  } else if (res.action?.type === "auto_scrape") {
    const th = res.action.threshold;
    if (th) { state.threshold = th; $("#thVal") && ($("#thVal").textContent = th); }
  }
}

/* ------------------------------------------------------------ 面板控制 */
function showSheet(id) {
  $("#overlay").classList.add("show");
  $(`#${id}`).classList.add("show");
}

function closeSheets() {
  $("#overlay").classList.remove("show");
  $$(".sheet").forEach((s) => s.classList.remove("show"));
}

/* ------------------------------------------------------------ 事件绑定 */
function bindEvents() {
  $$("#filters button").forEach((b) => b.addEventListener("click", () => {
    state.filter = b.dataset.filter;
    $$("#filters button").forEach((x) => x.classList.toggle("on", x === b));
    renderTracks();
  }));

  let qTimer;
  $("#q").addEventListener("input", (e) => {
    clearTimeout(qTimer);
    qTimer = setTimeout(() => { state.q = e.target.value; renderTracks(); }, 120);
  });

  $("#btnRefresh").addEventListener("click", () => state.dir && loadDir(state.dir));
  $("#btnAuto").addEventListener("click", () => runAuto(state.filter === "raw" ? "untagged" : "all"));
  $("#actAll").addEventListener("click", () => runAuto("all"));
  $("#actUntagged").addEventListener("click", () => runAuto("untagged"));
  $("#actSettings").addEventListener("click", openSettings);
  $("#btnSettings").addEventListener("click", openSettings);
  $("#btnAddRoot").addEventListener("click", () => { openSettings(); $("#newRoot").focus(); });

  $("#openAi").addEventListener("click", openAi);
  $("#aiSend").addEventListener("click", () => sendAi());
  $("#aiText").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendAi(); }
  });
  $("#aiText").addEventListener("input", (e) => {
    e.target.style.height = "auto";
    e.target.style.height = Math.min(110, e.target.scrollHeight) + "px";
  });
  $$("#aiChips .chip").forEach((c) => c.addEventListener("click", () => sendAi(c.textContent)));

  $("#overlay").addEventListener("click", closeSheets);
  $$("[data-close]").forEach((b) => b.addEventListener("click", closeSheets));

  $("#thRange").addEventListener("input", (e) => {
    state.threshold = +e.target.value;
    $("#thVal").textContent = state.threshold;
  });
  $("#swCover").addEventListener("click", () => {
    state.writeCover = !state.writeCover;
    $("#swCover").classList.toggle("on", state.writeCover);
  });
  $("#swLyrics").addEventListener("click", () => {
    state.writeLyrics = !state.writeLyrics;
    $("#swLyrics").classList.toggle("on", state.writeLyrics);
  });
  $("#swSkip").addEventListener("click", () => {
    state.skipTagged = !state.skipTagged;
    $("#swSkip").classList.toggle("on", state.skipTagged);
  });
  $("#swT2S").addEventListener("click", () => {
    state.t2sOutput = !state.t2sOutput;
    $("#swT2S").classList.toggle("on", state.t2sOutput);
  });
  $("#swAi").addEventListener("click", () => {
    state.aiAssist = !state.aiAssist;
    $("#swAi").classList.toggle("on", state.aiAssist);
  });

  $("#aiProvider").addEventListener("change", (e) => {
    const prev = AI_PRESETS[state.aiProvider] || {};
    state.aiProvider = e.target.value;
    const p = AI_PRESETS[state.aiProvider] || AI_PRESETS.custom;
    const base = $("#aiBase");
    const model = $("#aiModel");
    if (!base.value || base.value === prev.base) base.value = p.base;
    if (!model.value || model.value === prev.model) model.value = p.model;
    syncAiProviderUI();
    $("#aiTestMsg").textContent = p.hint;
  });

  $("#btnAiTest").addEventListener("click", async () => {
    const btn = $("#btnAiTest");
    btn.disabled = true;
    btn.textContent = "测试中…";
    $("#aiTestMsg").textContent = "正在连接…";
    try {
      const body = {
        ai_provider: state.aiProvider,
        ai_base_url: $("#aiBase").value.trim(),
        ai_model: $("#aiModel").value.trim(),
      };
      const key = $("#aiKey").value.trim();
      if (key) body.ai_api_key = key;
      const res = await api.aiTest(body);
      if (res.ok) {
        const models = res.models || [];
        $("#aiModelList").innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join("");
        if (!body.ai_model && models[0]) $("#aiModel").value = models[0];
        $("#aiTestMsg").textContent = `连接正常 · ${res.latency}ms${models.length ? ` · 可用模型 ${models.length} 个` : ""}`;
        toast("连接正常");
      } else {
        $("#aiTestMsg").textContent = res.error || "连接失败";
        toast("连接失败，检查地址或服务是否启动", "err");
      }
    } catch (e) {
      $("#aiTestMsg").textContent = e.message;
      toast(e.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = "测试连接";
    }
  });
  $$("#settings .chk").forEach((el) => el.addEventListener("click", () => {
    const src = el.dataset.src;
    if (state.sources.includes(src)) {
      if (state.sources.length === 1) { toast("至少保留一个数据源", "err"); return; }
      state.sources = state.sources.filter((s) => s !== src);
    } else {
      state.sources.push(src);
    }
    el.classList.toggle("on", state.sources.includes(src));
  }));
  $("#btnSaveSettings").addEventListener("click", saveSettings);
  $("#btnAddPath").addEventListener("click", async () => {
    const p = $("#newRoot").value.trim();
    if (!p) return;
    try {
      const tree = await req(`/api/tree?path=${enc(p)}`);
      const name = tree.name || p;
      state.settings.roots = state.settings.roots || [];
      if (!state.settings.roots.some((r) => r.path === p)) {
        state.settings.roots.push({ name, path: p });
      }
      $("#newRoot").value = "";
      renderRootEditor();
      toast(`已添加「${name}」，保存后生效`);
    } catch (e) {
      toast("路径无效或无法访问", "err");
    }
  });

  $("#jobClose").addEventListener("click", () => $("#jobbar").classList.remove("show"));
  $("#jobDetail").addEventListener("click", () => {
    const btn = $("#jobDetail");
    const open = !$("#jobList").classList.contains("show");
    $("#jobList").classList.toggle("show", open);
    btn.classList.toggle("on", open);
  });

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      openAi();
    }
    if (e.key === "Escape") closeSheets();
  });
}

/* ------------------------------------------------------------ 启动 */
async function boot() {
  bindEvents();
  renderInspector();
  try {
    const s = await api.state();
    state.settings = s;
    if (s.version) $("#appVer").textContent = `v${s.version}`;
    state.threshold = s.threshold ?? 85;
    state.writeCover = !!s.write_cover;
    state.writeLyrics = s.write_lyrics !== false;
    state.skipTagged = s.skip_tagged === true;
    state.t2sOutput = !!s.t2s_output;
    state.aiAssist = s.ai_assist !== false;
    state.aiLimit = s.ai_limit ?? 30;
    state.autoLimit = s.auto_limit ?? 400;
    state.sources = s.sources || state.sources;
    state.aiProvider = s.ai_provider || "openai";
    renderRoots();
    $("#aiStatus").textContent = aiStatusText();
    syncAiCard();
    const roots = s.roots || [];
    // last_dir 必须仍在目录列表里，否则回退到第一个，避免加载已删除的目录
    const last = s.last_dir && roots.some((r) => r.path === s.last_dir) ? s.last_dir : "";
    const first = last || roots[0]?.path;
    if (first) loadDir(first);
  } catch (e) {
    toast("无法连接服务", "err");
  }
}

boot();
