export const tokens = {
  get access() { return localStorage.getItem("access"); },
  get refresh() { return localStorage.getItem("refresh"); },
  set(access, refresh) {
    localStorage.setItem("access", access);
    if (refresh) localStorage.setItem("refresh", refresh);
  },
  clear() {
    localStorage.removeItem("access");
    localStorage.removeItem("refresh");
  },
};

let refreshing = null;
function refreshToken() {
  if (!tokens.refresh) return Promise.resolve(false);
  if (!refreshing) {
    refreshing = fetch("/api/auth/refresh/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh: tokens.refresh }),
    })
      .then(async (r) => {
        if (!r.ok) return false;
        const d = await r.json();
        tokens.set(d.access, d.refresh);
        return true;
      })
      .catch(() => false)
      .finally(() => { refreshing = null; });
  }
  return refreshing;
}

async function errorText(res) {
  try {
    const j = await res.json();
    if (typeof j === "string") return j;
    if (j.detail) return j.detail;
    return Object.entries(j).map(([k, v]) => `${k}: ${[].concat(v).join(" ")}`).join(" | ");
  } catch {
    return `Request failed (${res.status})`;
  }
}

async function request(path, { method = "GET", body, form, raw = false } = {}) {
  const send = () => {
    const headers = {};
    if (tokens.access) headers.Authorization = `Bearer ${tokens.access}`;
    let payload;
    if (form) payload = form;
    else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
    return fetch("/api" + path, { method, headers, body: payload });
  };
  const isLogin = path.startsWith("/auth/login") || path.startsWith("/auth/register");
  let res = await send();
  if (res.status === 401 && !isLogin && (await refreshToken())) res = await send();
  if (res.status === 401 && !isLogin) {
    tokens.clear();
    window.location.assign("/login");
    throw new Error("Session expired. Please sign in again.");
  }
  if (!res.ok) throw new Error(await errorText(res));
  if (raw) return res;
  return res.status === 204 ? null : res.json();
}

export const api = {
  get: (p) => request(p),
  post: (p, b) => request(p, { method: "POST", body: b ?? {} }),
  patch: (p, b) => request(p, { method: "PATCH", body: b }),
  del: (p) => request(p, { method: "DELETE" }),
  upload: (p, form) => request(p, { method: "POST", form }),
  blob: async (p) => (await request(p, { raw: true })).blob(),
};
