const BASE = import.meta.env.VITE_API_BASE || "";

export class ApiError extends Error {
  constructor(message, status = 0, code = "") {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

function parseBody(response) {
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return response.json();
  }
  return response.text();
}

export async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  let body = options.body;

  if (
    body &&
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof ArrayBuffer) &&
    !(body instanceof URLSearchParams) &&
    typeof body !== "string"
  ) {
    headers.set("Content-Type", "application/json");
    body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      ...options,
      headers,
      body,
    });
  } catch (error) {
    throw new ApiError(`无法连接后端服务：${error.message}`, 0, "network_error");
  }

  const payload = await parseBody(response);
  if (!response.ok) {
    const message =
      (payload && payload.error) || `请求失败（HTTP ${response.status}）`;
    throw new ApiError(message, response.status, payload?.code || "");
  }
  return payload;
}

export function getJson(path) {
  return api(path, { cache: "no-store" });
}

export function postJson(path, payload) {
  return api(path, { method: "POST", body: payload });
}
