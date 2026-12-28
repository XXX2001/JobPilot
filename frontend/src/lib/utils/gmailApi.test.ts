import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => {
	vi.unstubAllEnvs();
	vi.unstubAllGlobals();
});

describe('Gmail helpers with VITE_API_BASE_URL', () => {
	it('read from the backend address', async () => {
		vi.stubEnv('VITE_API_BASE_URL', 'http://localhost:8000');
		vi.resetModules();
		const urls: string[] = [];
		vi.stubGlobal('fetch', async (url: string) => {
			urls.push(url);
			return new Response('{"items": []}', { status: 200 });
		});
		const gmail = await import('../api/gmail');
		await gmail.fetchGmailStatus();
		await gmail.fetchUnlinked();
		await gmail.fetchThread(3);
		expect(urls).toEqual([
			'http://localhost:8000/api/gmail/status',
			'http://localhost:8000/api/correspondence/unlinked',
			'http://localhost:8000/api/correspondence/3'
		]);
	});
});
