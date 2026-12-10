// 跨浏览器 Native Messaging v1 + 独立桌面伴侣同进程桥接客户端
// 兼容 Firefox browser.*、Chrome / Edge / Brave chrome.* 以及 pywebview 桌面伴侣
// 浏览器端优先复用 connectNative 长连接，避免轮询期间在 Windows 反复冷启动 Python 进程。

export const HOST = "com.geminibridge.host";
const PORT_IDLE_TIMEOUT_MS = 60_000;
const REQUEST_TIMEOUT_MS = 15_000;

export function isDesktopApp() {
  try {
    const proto = globalThis.location?.protocol ?? "";
    if (proto === "moz-extension:" || proto === "chrome-extension:") return false;
    if (globalThis.__GEMINI_BRIDGE_DESKTOP__ === true) return true;
    if (typeof globalThis.pywebview?.api?.dispatch === "function") return true;
    const search = globalThis.location?.search ?? "";
    return new URLSearchParams(search).get("desktop") === "1";
  } catch {
    return false;
  }
}

function waitForDesktopApi(timeoutMs = 5000) {
  if (typeof globalThis.pywebview?.api?.dispatch === "function") {
    return Promise.resolve(globalThis.pywebview.api);
  }
  return new Promise((resolve, reject) => {
    let settled = false;
    const finish = (ok, val) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      globalThis.removeEventListener?.("pywebviewready", onReady);
      if (ok) resolve(val);
      else reject(val);
    };
    const onReady = () => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      }
    };
    const timer = setTimeout(() => {
      if (typeof globalThis.pywebview?.api?.dispatch === "function") {
        finish(true, globalThis.pywebview.api);
      } else {
        finish(
          false,
          Object.assign(new Error("桌面伴侣桥接尚未就绪，请稍后刷新重试。"), {
            code: "desktop_not_ready",
          })
        );
      }
    }, timeoutMs);
    globalThis.addEventListener?.("pywebviewready", onReady, { once: true });
  });
}

function classifyNativeError(rawMessage) {
  const text = String(rawMessage ?? "");
  const lower = text.toLowerCase();
  if (
    lower.includes("specified native messaging host not found") ||
    lower.includes("no such native application") ||
    lower.includes("native host has exited") ||
    lower.includes("access to the specified native messaging host is forbidden")
  ) {
    return {
      code: "host_not_installed",
      message: "未检测到本机 Gemini Bridge 通信助手（请先运行安装脚本并注册当前浏览器）。",
    };
  }
  return {
    code: "native_disconnected",
    message: text || "无法连接到本机 Gemini Bridge 助手。",
  };
}

function getNativeRuntime() {
  if (globalThis.browser?.runtime) return globalThis.browser.runtime;
  if (globalThis.chrome?.runtime) return globalThis.chrome.runtime;
  return null;
}

// 长连接 Native Messaging 端口管理器（FIFO 串行帧收发 + 空闲自动回收 + 断线重连）
const nativePortState = {
  host: null,
  port: null,
  inFlight: null,
  queue: [],
  idleTimer: null,
};

function clearIdleTimer() {
  if (nativePortState.idleTimer !== null) {
    clearTimeout(nativePortState.idleTimer);
    nativePortState.idleTimer = null;
  }
}

function scheduleIdleClose() {
  clearIdleTimer();
  if (!nativePortState.port || nativePortState.inFlight || nativePortState.queue.length > 0) return;
  nativePortState.idleTimer = setTimeout(() => {
    nativePortState.idleTimer = null;
    if (!nativePortState.inFlight && nativePortState.queue.length === 0) {
      closeNativePort();
    }
  }, PORT_IDLE_TIMEOUT_MS);
}

export function closeNativePort() {
  clearIdleTimer();
  const port = nativePortState.port;
  nativePortState.port = null;
  nativePortState.host = null;
  if (port) {
    try {
      port.disconnect();
    } catch {}
  }
}

function failInFlight(err) {
  const active = nativePortState.inFlight;
  nativePortState.inFlight = null;
  if (active) {
    clearTimeout(active.timer);
    active.reject(err);
  }
}

function ensureNativePort(host) {
  if (nativePortState.port && nativePortState.host === host) {
    return nativePortState.port;
  }
  closeNativePort();
  const runtime = getNativeRuntime();
  if (!runtime?.connectNative) return null;
  const port = runtime.connectNative(host);
  nativePortState.port = port;
  nativePortState.host = host;

  port.onMessage.addListener((reply) => {
    if (nativePortState.port !== port) return;
    const active = nativePortState.inFlight;
    nativePortState.inFlight = null;
    if (active) {
      clearTimeout(active.timer);
      active.resolve(reply);
    }
    pumpNativeQueue();
  });

  port.onDisconnect.addListener(() => {
    if (nativePortState.port !== port) return;
    clearIdleTimer();
    const lastErr =
      port.error?.message ??
      globalThis.chrome?.runtime?.lastError?.message ??
      globalThis.browser?.runtime?.lastError?.message ??
      "native host has exited";
    nativePortState.port = null;
    nativePortState.host = null;
    const info = classifyNativeError(lastErr);
    const err = Object.assign(new Error(info.message), { code: info.code });
    failInFlight(err);
    // 清空等待队列，避免旧请求悬挂
    while (nativePortState.queue.length > 0) {
      const next = nativePortState.queue.shift();
      next.reject(err);
    }
  });

  return port;
}

function pumpNativeQueue() {
  if (nativePortState.inFlight) return;
  const next = nativePortState.queue.shift();
  if (!next) {
    scheduleIdleClose();
    return;
  }
  clearIdleTimer();
  let port;
  try {
    port = ensureNativePort(next.host);
  } catch (err) {
    const info = classifyNativeError(err?.message ?? err);
    next.reject(Object.assign(new Error(info.message), { code: info.code }));
    pumpNativeQueue();
    return;
  }
  if (!port) {
    next.reject(
      Object.assign(new Error("当前浏览器环境未提供本机通信接口（nativeMessaging）。"), {
        code: "unavailable",
      })
    );
    pumpNativeQueue();
    return;
  }
  const timer = setTimeout(() => {
    if (nativePortState.inFlight !== entry) return;
    closeNativePort();
    failInFlight(
      Object.assign(new Error("本机通信响应超时，请稍后重试。"), { code: "native_timeout" })
    );
    pumpNativeQueue();
  }, REQUEST_TIMEOUT_MS);
  const entry = { resolve: next.resolve, reject: next.reject, timer };
  nativePortState.inFlight = entry;
  try {
    port.postMessage(next.payload);
  } catch (err) {
    closeNativePort();
    const info = classifyNativeError(err?.message ?? err);
    failInFlight(Object.assign(new Error(info.message), { code: info.code }));
    pumpNativeQueue();
  }
}

function sendViaPersistentPort(host, payload) {
  return new Promise((resolve, reject) => {
    nativePortState.queue.push({ host, payload, resolve, reject });
    pumpNativeQueue();
  });
}

async function sendNativeRaw(host, payload) {
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    return api.dispatch(payload);
  }
  const runtime = getNativeRuntime();
  if (runtime?.connectNative) {
    return sendViaPersistentPort(host, payload);
  }
  if (globalThis.browser?.runtime?.sendNativeMessage) {
    return globalThis.browser.runtime.sendNativeMessage(host, payload).catch((err) => {
      const info = classifyNativeError(err?.message ?? err);
      throw Object.assign(new Error(info.message), { code: info.code });
    });
  }
  if (globalThis.chrome?.runtime?.sendNativeMessage) {
    return new Promise((resolve, reject) => {
      try {
        globalThis.chrome.runtime.sendNativeMessage(host, payload, (reply) => {
          const lastErr = globalThis.chrome.runtime.lastError;
          if (lastErr) {
            const info = classifyNativeError(lastErr.message);
            reject(Object.assign(new Error(info.message), { code: info.code }));
            return;
          }
          resolve(reply);
        });
      } catch (err) {
        const info = classifyNativeError(err?.message ?? err);
        reject(Object.assign(new Error(info.message), { code: info.code }));
      }
    });
  }
  return Promise.reject(
    Object.assign(new Error("当前浏览器环境未提供本机通信接口（nativeMessaging）。"), {
      code: "unavailable",
    })
  );
}

async function request(op, fields = {}) {
  const reply = await sendNativeRaw(HOST, { v: 1, op, ...fields });
  if (reply?.v !== 1 || reply.ok !== true) {
    throw Object.assign(new Error(reply?.error?.message ?? "本机消息协议不匹配"), {
      code: reply?.error?.code ?? "protocol",
    });
  }
  return reply.data;
}

export const getDashboard = () => request("dashboard.get");

export const saveProjectPolicy = (projectId, policy, revision) =>
  request("policy.save", { projectId, policy, revision });

export async function listApprovals() {
  const items = [];
  let cursor = null;
  do {
    const page = await request("approvals.list", cursor ? { cursor } : {});
    items.push(...(page?.items ?? []));
    cursor = page?.nextCursor ?? null;
  } while (cursor);
  return { items };
}

export const decideApproval = (id, decision) => request("approvals.decide", { id, decision });

export const listActivity = (cursor = null) => request("activity.list", { cursor });

export const revealPath = (path, projectId = null) => request("path.reveal", { path, projectId });

export const resolveFileCard = (fileRef, chatPath) =>
  request("fileCards.resolve", { fileRef, chatPath });

export const revealFileCard = (fileRef, chatPath) =>
  request("fileCards.reveal", { fileRef, chatPath });

export const addWorkspace = (path, name = "", makeDefault = false) =>
  request("projects.add", { path, name, makeDefault });

export async function removeWorkspace(projectId) {
  const pid = String(projectId ?? "").trim();
  if (isDesktopApp()) {
    const api = await waitForDesktopApi();
    if (typeof api.remove_project === "function") {
      const reply = await api.remove_project(pid);
      if (!reply?.ok) {
        throw Object.assign(new Error(reply?.error || "移除工作区失败。"), {
          code: reply?.code || "remove_failed",
        });
      }
      return reply;
    }
  }
  return request("projects.remove", { projectId: pid });
}

export const stopCall = (id) => request("calls.stop", { id });

export const enqueueNote = (text, mode = "note", cid = "*", options = {}) =>
  request("notes.enqueue", {
    text,
    mode,
    cid,
    ...(options?.sessionPath ? { sessionPath: options.sessionPath } : {}),
    ...(options?.scope ? { scope: options.scope } : {}),
    ...(options?.from ? { from: options.from } : {}),
  });

export const cancelNote = (id) => request("notes.cancel", { id });

export const chatTicket = (cid, path, draftToken, lookupOnly = false) =>
  request("session.ticket", { cid, path, lookupOnly, ...(draftToken ? { draftToken } : {}) });

export const setSessionMode = (cid, path, mode) =>
  request("session.mode", { cid, path, mode });

export const setLanguage = (lang) =>
  request("prefs.setLanguage", { lang: String(lang ?? "auto") });

// 以下为独立桌面伴侣专属桥接调用（浏览器扩展环境不使用）
export async function getDesktopInfo() {
  const api = await waitForDesktopApi();
  return api.get_desktop_info();
}

export async function approveLink(rawCode) {
  const api = await waitForDesktopApi();
  return api.approve_link(String(rawCode ?? ""));
}

export async function pickFolderAndAdd() {
  const api = await waitForDesktopApi();
  return api.pick_folder_and_add();
}

export async function copyDesktopText(text) {
  const api = await waitForDesktopApi();
  return api.copy_text(String(text ?? ""));
}

export async function setAlwaysOnTop(enabled) {
  const api = await waitForDesktopApi();
  return api.set_always_on_top(Boolean(enabled));
}

export async function openSkillFolder() {
  const api = await waitForDesktopApi();
  return api.open_skill_folder();
}

export async function startDesktopService(config) {
  const api = await waitForDesktopApi();
  return api.start_service(config ?? null);
}

export async function stopDesktopService() {
  const api = await waitForDesktopApi();
  return api.stop_service();
}

export async function restartDesktopService(config) {
  const api = await waitForDesktopApi();
  return api.restart_service(config ?? null);
}

export async function rotateSecretUrl() {
  const api = await waitForDesktopApi();
  return api.rotate_secret_url();
}
