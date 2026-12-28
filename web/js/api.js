export async function apiRequest(path, options = {}) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || data.error || `请求失败（HTTP ${response.status}）`);
  }
  return data;
}

export function apiGet(path) {
  return apiRequest(path);
}

export function apiPost(path, body = {}) {
  return apiRequest(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function apiPatch(path, body = {}) {
  return apiRequest(path, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function apiDelete(path) {
  return apiRequest(path, { method: "DELETE" });
}

export function subscribeEvents(handlers) {
  let source = null;
  let reconnectTimer = null;

  function connect() {
    if (source) source.close();
    source = new EventSource("/api/events");
    source.addEventListener("connected", () => handlers.onConnected?.());
    for (const evt of ["collections_changed", "items_changed", "jobs_changed", "job_log", "auth_changed", "settings_changed"]) {
      source.addEventListener(evt, (e) => {
        let payload = {};
        try { payload = JSON.parse(e.data); } catch {}
        handlers.onEvent?.(evt, payload);
      });
    }
    source.onerror = () => {
      handlers.onDisconnected?.();
      source.close();
      clearTimeout(reconnectTimer);
      reconnectTimer = setTimeout(connect, 2500);
    };
  }

  connect();
  return () => {
    clearTimeout(reconnectTimer);
    if (source) source.close();
  };
}
