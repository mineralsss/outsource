const DEFAULT_API_BASE_URL = 'http://127.0.0.1:8000';

export const API_BASE_URL = (import.meta.env.VITE_BACKEND_URL || DEFAULT_API_BASE_URL).replace(/\/$/, '');
const API_KEY = import.meta.env.VITE_AI_API_KEY;

export function apiUrl(path) {
  return `${API_BASE_URL}${path.startsWith('/') ? path : `/${path}`}`;
}

export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (API_KEY) {
    headers.set('Authorization', `Bearer ${API_KEY}`);
  }

  return fetch(apiUrl(path), {
    ...options,
    headers,
  });
}
