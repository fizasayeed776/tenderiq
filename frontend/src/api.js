localStorage.removeItem("access_token");
localStorage.removeItem("refresh_token");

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

const genericErrors = {
  400: "Please check the information and try again.",
  403: "You don't have permission to do that.",
  404: "We couldn't find that item. Refresh the page and try again.",
  413: "The file is larger than 25 MB. Choose a smaller file.",
  429: "The service is temporarily busy. Please wait a moment and try again.",
};

function readableValue(value) {
  if (Array.isArray(value)) return value.map(readableValue).filter(Boolean).join(" ");
  if (value && typeof value === "object") return Object.values(value).map(readableValue).filter(Boolean).join(" ");
  return typeof value === "string" ? value : "";
}

async function errorDetails(res) {
  if (res.status >= 500) return { message: "Something went wrong on our end. Please try again in a moment." };
  try {
    const j = await res.json();
    if (typeof j === "string") return { message: j };
    if (j.detail) return { message: readableValue(j.detail), looksLikeRfp: Boolean(j.looks_like_rfp) };
    const fields = Object.entries(j)
      .map(([key, value]) => {
        const message = readableValue(value);
        if (key === "file" && message === "The submitted file is empty.") return "This file is empty. Choose a file with content.";
        return message;
      })
      .filter(Boolean);
    return {
      message: fields.join(" ") || genericErrors[res.status] || "We couldn't complete that request. Please try again.",
      looksLikeRfp: Boolean(j.looks_like_rfp),
    };
  } catch {
    return { message: genericErrors[res.status] || "We couldn't complete that request. Please try again." };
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
  let res;
  try {
    res = await send();
  } catch {
    throw new Error("We couldn't connect to TenderIQ. Check your connection and try again.");
  }
  if (res.status === 401 && !isLogin && (await refreshToken())) {
    try {
      res = await send();
    } catch {
      throw new Error("We couldn't connect to TenderIQ. Check your connection and try again.");
    }
  }
  if (res.status === 401 && !isLogin) {
    tokens.clear();
    window.location.assign("/login");
    throw new Error("Session expired. Please sign in again.");
  }
  if (!res.ok) {
    const details = await errorDetails(res);
    const error = new Error(details.message);
    error.looksLikeRfp = details.looksLikeRfp || false;
    throw error;
  }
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

const ALLOWED_EXTENSIONS = new Set(["pdf", "docx", "txt", "png", "jpg", "jpeg"]);
export function validateUploadFile(file) {
  if (!file) return "Choose a file first.";
  if (file.size === 0) return "This file is empty. Choose a file with content.";
  const extension = file.name.split(".").pop()?.toLowerCase();
  if (extension === "csv") return "CSV files are not supported. Use PDF, DOCX, TXT, PNG or JPG.";
  if (!extension || !ALLOWED_EXTENSIONS.has(extension)) {
    return "Choose a PDF, DOCX, TXT, PNG, JPG or JPEG file.";
  }
  if (file.size > 25 * 1024 * 1024) return "The file is larger than 25 MB. Choose a smaller file.";
  return "";
}

export function friendlyDocumentError(message) {
  const text = String(message || "").toLowerCase();
  if (text.includes("password") || text.includes("encrypted")) {
    return "This PDF is password protected. Remove the password and upload it again.";
  }
  if (text.includes("readable text")) {
    return "No readable text was found. Check that the document is not blank or image-only, then upload it again.";
  }
  if (text.includes("damaged") || text.includes("could not be opened") || text.includes("cannot open")) {
    return "This PDF is damaged or could not be opened. Repair it and upload it again.";
  }
  return "The document could not be processed. Check that it is readable and upload it again.";
}

export function friendlyProposalError() {
  return "The new draft could not be completed. Your previous proposal content is unchanged.";
}
