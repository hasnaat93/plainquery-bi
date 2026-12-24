// Thin fetch wrapper around /api. Contract by the lead; shapes are in plainquery/api_models.py.
// Resolves with parsed JSON; on an error body {error:{code,message,detail}} rejects with ApiFailure.
export class ApiFailure extends Error {
  constructor(status, error) {
    super(error?.message ?? `HTTP ${status}`);
    this.status = status;
    this.code = error?.code ?? 'http_error';
    this.detail = error?.detail ?? {};
  }
}

export async function api(path, options = {}) {
  const { method = 'GET', body, signal } = options;
  let res;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
    throw new ApiFailure(0, { code: 'network', message: 'The server could not be reached.' });
  }
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON error page */ }
  if (!res.ok) throw new ApiFailure(res.status, data?.error);
  return data;
}
