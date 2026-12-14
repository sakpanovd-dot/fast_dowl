// Fast Dowl — фоновый service worker.
// Держит соединение с локальным хостом (Native Messaging), хранит состояние задач
// в chrome.storage.session, чтобы popup мог его показать после переоткрытия.

const HOST_NAME = 'com.fastdowl.host';
const IDLE_DISCONNECT_MS = 30_000;
const ACTIVE = new Set(['queued', 'preparing', 'downloading', 'processing']);

let port = null;
let idleTimer = null;
// Обновления от хоста применяем, только когда ничего не качается.
let pendingReload = false;   // файлы расширения обновлены -> chrome.runtime.reload()
let pendingRestart = false;  // host.exe подменён -> переподключиться, чтобы запустился новый
let hostUpdating = false;    // хост качает своё обновление — не закрывать соединение
let state = { tasks: {}, host: { status: 'unknown' } };
const ready = loadState();

async function loadState() {
  const saved = await chrome.storage.session.get(['tasks', 'host']);
  state.tasks = saved.tasks || {};
  state.host = saved.host || { status: 'unknown' };
  // Если service worker перезапустился, связь с хостом уже потеряна.
  let changed = false;
  for (const t of Object.values(state.tasks)) {
    if (ACTIVE.has(t.status)) {
      t.status = 'error';
      t.error = 'Скачивание прервано';
      changed = true;
    }
  }
  if (changed) await save();
  updateBadge();
}

function save() {
  return chrome.storage.session.set({ tasks: state.tasks, host: state.host });
}

function setHost(patch) {
  state.host = { ...state.host, ...patch };
  save();
}

function activeTasks() {
  return Object.values(state.tasks).filter((t) => ACTIVE.has(t.status));
}

// ---------- соединение с хостом ----------

function ensurePort() {
  clearTimeout(idleTimer);
  if (port) return port;
  try {
    port = chrome.runtime.connectNative(HOST_NAME);
  } catch (e) {
    setHost({ status: 'missing', message: String(e) });
    return null;
  }
  port.onMessage.addListener(onHostMessage);
  port.onDisconnect.addListener(() => {
    const err = chrome.runtime.lastError?.message || '';
    port = null;
    hostUpdating = false;
    clearTimeout(idleTimer);
    if (/not found|not registered|Specified native messaging host/i.test(err)) {
      setHost({ status: 'missing', message: err });
    } else if (err) {
      setHost({ status: 'error', message: err });
    } else {
      setHost({ status: 'unknown' });
    }
    for (const t of activeTasks()) {
      t.status = 'error';
      t.error = 'Связь с host.exe потеряна' + (err ? `: ${err}` : '');
    }
    save();
    updateBadge();
  });
  setHost({ status: 'connecting' });
  port.postMessage({ type: 'hello' });
  return port;
}

function scheduleIdleDisconnect() {
  clearTimeout(idleTimer);
  if (activeTasks().length || state.host.status === 'preparing' || hostUpdating) return;
  idleTimer = setTimeout(() => {
    if (port && !activeTasks().length) {
      port.disconnect();
      port = null;
      setHost({ status: 'unknown' });
    }
  }, IDLE_DISCONNECT_MS);
}

function send(msg) {
  const p = ensurePort();
  if (!p) return false;
  p.postMessage(msg);
  return true;
}

function onHostMessage(msg) {
  const t = msg.id ? state.tasks[msg.id] : null;
  switch (msg.type) {
    case 'hello':
      setHost({
        status: msg.ready ? 'ok' : 'preparing',
        version: msg.version,
        ytdlp: msg.ytdlp,
        defaultDir: msg.default_dir,
        message: msg.message || '',
      });
      break;
    case 'deps':
      // Хост докачивает/обновляет yt-dlp, ffmpeg, deno.
      setHost({ status: msg.ready ? 'ok' : 'preparing', message: msg.message || '', ytdlp: msg.ytdlp || state.host.ytdlp });
      break;
    case 'info':
      if (t) {
        t.title = msg.title || t.title;
        t.videoId = msg.video_id;
      }
      break;
    case 'progress':
      if (t && ACTIVE.has(t.status)) {
        t.status = msg.status || 'downloading';
        if (msg.percent != null) t.percent = msg.percent;
        t.stage = msg.stage || t.stage;
        t.speed = msg.speed;
        t.eta = msg.eta;
      }
      break;
    case 'done':
      if (t) {
        t.status = 'done';
        t.percent = 100;
        t.file = msg.file;
        notify(t, 'Готово', t.title || msg.file);
      }
      break;
    case 'error':
      if (t) {
        t.status = 'error';
        t.error = msg.message;
        t.error = explainError(msg.message || '', t);
        notify(t, 'Ошибка скачивания', `${t.title || t.url}\n${msg.message}`);
      }
      break;
    case 'cancelled':
      if (t) t.status = 'cancelled';
      break;
    case 'pickdir':
      if (msg.path) chrome.storage.local.set({ dir: msg.path });
      break;
    case 'ext_updated':
      // В режиме разработки расширение может грузиться из другой папки — тогда версия уже та же.
      if (msg.version !== chrome.runtime.getManifest().version) pendingReload = true;
      break;
    case 'host_updated':
      pendingRestart = true;
      break;
    case 'self_update':
      hostUpdating = !!msg.busy;
      break;
  }
  save();
  updateBadge();
  applyPendingUpdates();
  scheduleIdleDisconnect();
}

function applyPendingUpdates() {
  if (activeTasks().length) return;
  if (pendingRestart && port) {
    pendingRestart = false;
    const p = port;
    port = null;
    p.disconnect();
    // Новый host.exe при старте обновит файлы расширения и пришлёт ext_updated.
    setTimeout(() => ensurePort(), 500);
    return;
  }
  if (pendingReload) {
    pendingReload = false;
    save().then(() => chrome.runtime.reload());
  }
}

// ---------- куки сайта ----------

// Регистрируемый домен без списка публичных суффиксов: www.instagram.com -> instagram.com,
// bbc.co.uk -> bbc.co.uk. Для наших целей (куки сайта) этой эвристики достаточно.
function baseDomain(hostname) {
  const parts = hostname.replace(/\.$/, '').split('.');
  if (parts.length <= 2) return hostname;
  const tld = parts[parts.length - 1];
  const sld = parts[parts.length - 2];
  const take = tld.length === 2 && sld.length <= 3 ? 3 : 2;
  return parts.slice(-take).join('.');
}

// Куки, по которым видно, что пользователь вошёл в аккаунт на популярных сайтах.
const LOGIN_COOKIES = new Set([
  'LOGIN_INFO', 'SAPISID', '__Secure-3PAPISID', // YouTube / Google
  'sessionid', 'ds_user_id',                    // Instagram, TikTok
  'auth_token',                                 // X / Twitter
  'c_user',                                     // Facebook
  'remixsid',                                   // VK
  'reddit_session',                             // Reddit
]);

// Куки сайта из Chrome в формате Netscape (его понимает yt-dlp --cookies).
// --cookies-from-browser на Windows не работает: Chrome шифрует куки (app-bound encryption).
async function siteCookies(url) {
  let list = [];
  try {
    list = await chrome.cookies.getAll({ domain: baseDomain(new URL(url).hostname) });
  } catch (e) {
    console.warn('cookies.getAll failed', e);
  }
  const lines = ['# Netscape HTTP Cookie File'];
  for (const c of list) {
    const domain = c.hostOnly ? c.domain : (c.domain.startsWith('.') ? c.domain : `.${c.domain}`);
    const expires = c.session || !c.expirationDate ? 0 : Math.floor(c.expirationDate);
    lines.push([
      (c.httpOnly ? '#HttpOnly_' : '') + domain,
      c.hostOnly ? 'FALSE' : 'TRUE',
      c.path || '/',
      c.secure ? 'TRUE' : 'FALSE',
      expires,
      c.name,
      c.value,
    ].join('\t'));
  }
  const loggedIn = list.some((c) => LOGIN_COOKIES.has(c.name));
  return { text: lines.join('\n') + '\n', count: list.length, loggedIn };
}

// Понятные пояснения к частым ошибкам yt-dlp.
function explainError(m, t) {
  let site = '';
  try { site = new URL(t.url).hostname.replace(/^www\./, ''); } catch {}
  if (/Unsupported URL/i.test(m)) {
    return `Сайт ${site} не поддерживается или на этой странице нет видео. (${m})`;
  }
  if (/Sign in|log ?in|logged.?in|login required|not a bot|confirm your age|age.?restricted|members-only|Private video|cookies/i.test(m)) {
    return (t.loggedIn
      ? `${site} отказал даже с вашим аккаунтом. Откройте видео в Chrome, убедитесь, что оно воспроизводится, и попробуйте снова. `
      : `${site} требует вход в аккаунт. Войдите на сайт в этом Chrome и повторите. `) + `(${m})`;
  }
  if (/No video formats found|no video in this post|There is no video/i.test(m)) {
    return `На этой странице не найдено видео. (${m})`;
  }
  return m;
}

// ---------- значок и уведомления ----------

function updateBadge() {
  const act = activeTasks();
  if (!act.length) {
    chrome.action.setBadgeText({ text: '' });
    return;
  }
  const avg = Math.round(act.reduce((s, t) => s + (t.percent || 0), 0) / act.length);
  chrome.action.setBadgeBackgroundColor({ color: '#cc0000' });
  chrome.action.setBadgeText({ text: act.length > 1 ? `${act.length}·` : `${avg}%` });
}

function notify(task, title, message) {
  chrome.notifications.create(`fd-${task.id}`, {
    type: 'basic',
    iconUrl: 'icons/128.png',
    title,
    message: String(message).slice(0, 300),
  });
}

chrome.notifications.onClicked.addListener((nid) => {
  const id = nid.replace(/^fd-/, '');
  const t = state.tasks[id];
  if (t?.file) send({ type: 'open', path: t.file });
  chrome.notifications.clear(nid);
});

// ---------- команды от popup ----------

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  ready.then(async () => {
    switch (msg.cmd) {
      case 'ping':
        // Подключаемся, чтобы узнать, установлен ли хост.
        if (!port) ensurePort();
        scheduleIdleDisconnect();
        break;
      case 'download': {
        // Защита от дублей: то же видео в том же качестве уже качается.
        if (activeTasks().some((t) => t.url === msg.url && t.preset === msg.preset)) break;
        const id = crypto.randomUUID();
        state.tasks[id] = {
          id,
          url: msg.url,
          title: msg.title || msg.url,
          preset: msg.preset,
          status: 'queued',
          percent: 0,
          created: Date.now(),
        };
        await save();
        const cookies = await siteCookies(msg.url);
        state.tasks[id].loggedIn = cookies.loggedIn;
        if (!send({
          type: 'download', id, url: msg.url, preset: msg.preset, dir: msg.dir || '',
          cookies: cookies.count ? cookies.text : '',
        })) {
          state.tasks[id].status = 'error';
          state.tasks[id].error = 'host.exe не установлен';
        }
        await save();
        updateBadge();
        break;
      }
      case 'cancel':
        if (port) port.postMessage({ type: 'cancel', id: msg.id });
        break;
      case 'clear':
        for (const [id, t] of Object.entries(state.tasks)) {
          if (!ACTIVE.has(t.status)) delete state.tasks[id];
        }
        await save();
        scheduleIdleDisconnect();
        break;
      case 'pickDir':
        send({ type: 'pickdir', current: msg.current || '' });
        break;
      case 'open':
        send({ type: 'open', path: msg.path });
        scheduleIdleDisconnect();
        break;
    }
    reply({ ok: true });
  });
  return true;
});
