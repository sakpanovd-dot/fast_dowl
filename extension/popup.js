// Fast Dowl — popup. Текущая страница, выбор качества, кнопка «Скачать», список задач.

const $ = (id) => document.getElementById(id);
const ACTIVE = new Set(['queued', 'preparing', 'downloading', 'processing']);
const PRESET_NAMES = { best: 'Лучшее', 1080: '1080p', 720: '720p', 480: '480p', audio: 'MP3' };

let video = null; // { url, title, site }
let preset = 'best';
let hostState = { status: 'unknown' };
let tasks = {};

// YouTube приводим к каноничной ссылке на одно видео (без list= и прочих параметров).
function youtubeUrl(u) {
  const host = u.hostname.replace(/^(www|m|music)\./, '');
  let id = null;
  if (host === 'youtube.com') {
    if (u.pathname === '/watch') id = u.searchParams.get('v');
    else {
      const m = u.pathname.match(/^\/(shorts|live|embed)\/([\w-]{11})/);
      if (m) id = m[2];
    }
  } else if (host === 'youtu.be') {
    id = u.pathname.slice(1, 12);
  } else {
    return undefined; // не YouTube
  }
  return id && /^[\w-]{11}$/.test(id) ? `https://www.youtube.com/watch?v=${id}` : null;
}

// Возвращает ссылку для yt-dlp или null, если страница точно не подходит.
function pageUrl(rawUrl) {
  let u;
  try { u = new URL(rawUrl); } catch { return null; }
  if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
  const yt = youtubeUrl(u);
  if (yt !== undefined) return yt; // YouTube: только страницы видео
  u.hash = '';
  return u.toString();
}

function cleanTitle(title, url) {
  return (title || url)
    .replace(/^\(\d+\)\s*/, '')                // счётчик уведомлений «(3) ...»
    .replace(/\s*[-|•]\s*(YouTube|TikTok|Instagram|VK|ВКонтакте)$/i, '');
}

async function init() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = tab?.url ? pageUrl(tab.url) : null;
  if (url) {
    const site = new URL(url).hostname.replace(/^www\./, '');
    video = { url, site, title: cleanTitle(tab.title, url) };
    $('video-site').textContent = site;
    $('video-title').textContent = video.title;
    $('form').classList.remove('hidden');
    $('download').classList.remove('hidden');
  } else {
    $('video-title').classList.add('hidden');
    $('not-page').classList.remove('hidden');
  }

  const saved = await chrome.storage.local.get(['dir', 'preset']);
  $('dir').value = saved.dir || '';
  selectPreset(PRESET_NAMES[saved.preset] ? saved.preset : 'best');

  const s = await chrome.storage.session.get(['tasks', 'host']);
  render(s.tasks || {}, s.host || {});

  chrome.runtime.sendMessage({ cmd: 'ping' });
}

function selectPreset(p) {
  preset = p;
  for (const b of $('presets').querySelectorAll('button')) {
    b.setAttribute('aria-checked', String(b.dataset.preset === p));
  }
  updateDownloadButton();
}

// Кнопка «Скачать»: блокируется, если это видео в этом качестве уже качается.
function updateDownloadButton() {
  const btn = $('download');
  const hint = $('download-hint');
  if (!video) return;
  if (hostState.status === 'missing') {
    btn.disabled = true;
    hint.textContent = '';
    return;
  }
  const dup = Object.values(tasks).find((t) => ACTIVE.has(t.status) && t.url === video.url && t.preset === preset);
  btn.disabled = !!dup;
  btn.textContent = dup ? 'Уже скачивается…' : `Скачать · ${PRESET_NAMES[preset]}`;
  const done = Object.values(tasks).find((t) => t.status === 'done' && t.url === video.url && t.preset === preset);
  hint.textContent = !dup && done ? 'Это видео в этом качестве уже скачано' : '';
}

function render(newTasks, host) {
  tasks = newTasks;
  hostState = host;
  $('host-missing').classList.toggle('hidden', host.status !== 'missing');
  $('host-preparing').classList.toggle('hidden', host.status !== 'preparing');
  $('host-preparing-text').textContent = host.message || 'Подготовка компонентов…';
  const errBox = $('host-error');
  errBox.classList.toggle('hidden', host.status !== 'error');
  errBox.textContent = host.status === 'error' ? `Ошибка host.exe: ${host.message}` : '';

  if (host.defaultDir) $('dir').placeholder = host.defaultDir;
  $('footer').textContent = host.version
    ? `host ${host.version}${host.ytdlp ? ` · yt-dlp ${host.ytdlp}` : ''}`
    : '';

  const list = Object.values(tasks).sort((a, b) => b.created - a.created);
  $('tasks-section').classList.toggle('hidden', !list.length);
  $('tasks').replaceChildren(...list.map(renderTask));
  updateDownloadButton();
}

function renderTask(t) {
  const li = document.createElement('li');
  const title = document.createElement('div');
  title.className = 'task-title';
  title.textContent = t.title || t.url;
  title.title = `${title.textContent}\n${t.url}`;
  li.append(title);

  const row = document.createElement('div');
  row.className = 'task-row';
  const bar = document.createElement('div');
  bar.className = 'bar';
  const fill = document.createElement('div');
  fill.style.width = `${Math.max(0, Math.min(100, t.percent || 0))}%`;
  bar.append(fill);
  row.append(bar);

  if (ACTIVE.has(t.status)) {
    const cancel = document.createElement('button');
    cancel.textContent = 'Отмена';
    cancel.onclick = () => chrome.runtime.sendMessage({ cmd: 'cancel', id: t.id });
    row.append(cancel);
  } else if (t.status === 'done' && t.file) {
    const open = document.createElement('button');
    open.textContent = 'Показать';
    open.onclick = () => chrome.runtime.sendMessage({ cmd: 'open', path: t.file });
    row.append(open);
  }
  li.append(row);

  const meta = document.createElement('div');
  meta.className = 'task-meta';
  meta.textContent = describe(t);
  if (t.status === 'error') meta.classList.add('err');
  if (t.status === 'done') meta.classList.add('ok');
  li.append(meta);
  return li;
}

function describe(t) {
  const p = PRESET_NAMES[t.preset] || t.preset;
  switch (t.status) {
    case 'queued': return `${p} · в очереди`;
    case 'preparing': return `${p} · подготовка…`;
    case 'downloading': {
      const parts = [p];
      if (t.stage) parts.push(t.stage);
      parts.push(`${(t.percent || 0).toFixed(1)}%`);
      if (t.speed) parts.push(t.speed);
      if (t.eta) parts.push(`осталось ${t.eta}`);
      return parts.join(' · ');
    }
    case 'processing':
      if (t.stage === 'конвертация') return `${p} · конвертирую для WhatsApp… ${(t.percent || 0).toFixed(0)}%`;
      return `${p} · обработка (ffmpeg)…`;
    case 'done': return `Готово: ${t.file || ''}`;
    case 'cancelled': return 'Отменено';
    case 'error': return `Ошибка: ${t.error || 'неизвестная'}`;
    default: return t.status;
  }
}

// ---------- обработчики ----------

$('presets').addEventListener('click', (e) => {
  const p = e.target?.closest('button')?.dataset?.preset;
  if (!p) return;
  selectPreset(p);
  chrome.storage.local.set({ preset: p });
});

$('download').addEventListener('click', () => {
  if (!video || $('download').disabled) return;
  $('download').disabled = true; // от двойного клика; разблокирует render()
  chrome.runtime.sendMessage({
    cmd: 'download',
    url: video.url,
    title: video.title,
    preset,
    dir: $('dir').value.trim(),
  });
});

$('dir').addEventListener('change', () => {
  chrome.storage.local.set({ dir: $('dir').value.trim() });
});

$('pick-dir').addEventListener('click', () => {
  chrome.runtime.sendMessage({ cmd: 'pickDir', current: $('dir').value.trim() || hostState.defaultDir || '' });
});

$('clear').addEventListener('click', () => chrome.runtime.sendMessage({ cmd: 'clear' }));

chrome.storage.onChanged.addListener(async (changes, area) => {
  if (area === 'local' && changes.dir) $('dir').value = changes.dir.newValue || '';
  if (area === 'session') {
    const s = await chrome.storage.session.get(['tasks', 'host']);
    render(s.tasks || {}, s.host || {});
  }
});

init();
