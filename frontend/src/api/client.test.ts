import { afterEach, describe, expect, it, vi } from 'vitest';

describe('api client', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it.each(['/settings/litellm', '/settings/litellm/models'])('keeps keys out of error reports for %s', async path => {
    vi.stubGlobal('window', { location: new URL('https://example.org/') });
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValueOnce(new Response('{"detail":"unavailable"}', { status: 503 }));
    vi.stubGlobal('fetch', fetchMock);
    const { api } = await import('./client');
    const { getNetworkErrors } = await import('../utils/errorStore');
    await expect(api.post(path, { api_key: 'test' })).rejects.toThrow('offline');
    await expect(api.post(path, { api_key: 'test' })).rejects.toThrow('unavailable');
    expect(getNetworkErrors()).toHaveLength(2);
    for (const error of getNetworkErrors()) expect(error.requestBody).toBeUndefined();
  });

  it('sends requests when API base URL is relative', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '/api/v1');
    vi.stubGlobal('window', { location: new URL('http://jira-analytics.api-n1.onyx.local/login') });
    const fetchMock = vi.fn().mockResolvedValue(new Response('{"ok":true}', {
      status: 200,
      headers: { 'content-type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetchMock);

    const { api } = await import('./client');

    await api.post('/auth/login', { email: 'user@example.com', password: 'password' });

    expect(fetchMock).toHaveBeenCalledWith(
      'http://jira-analytics.api-n1.onyx.local/api/v1/auth/login',
      expect.objectContaining({ method: 'POST', credentials: 'include' }),
    );
  });

  it('defaults to same-origin API URL when base URL is not configured', async () => {
    vi.stubEnv('VITE_API_BASE_URL', '');
    vi.stubGlobal('window', { location: new URL('http://jira-analytics2.api-n1.onyx.local/login') });
    const fetchMock = vi.fn().mockResolvedValue(new Response('{"ok":true}', {
      status: 200,
      headers: { 'content-type': 'application/json' },
    }));
    vi.stubGlobal('fetch', fetchMock);

    const { api } = await import('./client');

    await api.get('/auth/me');

    expect(fetchMock).toHaveBeenCalledWith(
      'http://jira-analytics2.api-n1.onyx.local/api/v1/auth/me',
      expect.objectContaining({ method: 'GET', credentials: 'include' }),
    );
  });
});
