import { describe, expect, it } from 'vitest';
import { ApiError } from '$lib/api';
import { canConfirm, connectionProblem, errorText, formBody, needsPlainHttpYes, pickModel, whatIsSent } from './formModel';
import type { FormState } from './formModel';

const state = (overrides: Partial<FormState> = {}): FormState => ({
	mode: 'local', shownFor: 'local', shown: ['Server disclosure.'],
	url: 'https://models.example.test/v1', keepsHiddenUrl: false, hiddenPlainHttp: false,
	model: 'example-model', plainHttpOk: false, ...overrides
});

describe('form confirmation', () => {
	it('nothing can be confirmed before the text of the chosen mode is shown', () => {
		for (const overrides of [{ mode: null }, { shownFor: null }, { shownFor: 'auto' }, { shown: [] }] as Partial<FormState>[]) {
			expect(canConfirm(state(overrides))).toBe(false);
		}
		expect(canConfirm(state())).toBe(true);
	});
	it('plain HTTP needs the second box', () => {
		const url = 'http://models.example.test/v1';
		expect(canConfirm(state({ url }))).toBe(false);
		expect(canConfirm(state({ url, plainHttpOk: true }))).toBe(true);
	});
	it('requires local fields only for local and automatic modes', () => {
		for (const mode of ['local', 'auto'] as const) {
			expect(canConfirm(state({ mode, shownFor: mode, model: ' ' }))).toBe(false);
			expect(canConfirm(state({ mode, shownFor: mode, url: ' ' }))).toBe(false);
		}
		for (const mode of ['off', 'claude'] as const) {
			expect(canConfirm(state({ mode, shownFor: mode, url: '', model: '' }))).toBe(true);
		}
	});
	it('keeps a hidden address without inventing a new one', () => {
		const hidden = state({ url: '', keepsHiddenUrl: true, hiddenPlainHttp: true, plainHttpOk: true });
		expect(canConfirm(hidden)).toBe(true);
		expect(formBody(hidden)).toEqual({ mode: 'local', model: 'example-model', plain_http_ok: true });
		expect(formBody({ ...hidden, plainHttpOk: false }).plain_http_ok).toBe(false);
	});
	it('asks the second yes for a hidden address only when the server says it uses plain HTTP', () => {
		const hidden = state({ url: '', keepsHiddenUrl: true });
		expect(canConfirm(hidden)).toBe(true);
		expect(canConfirm({ ...hidden, hiddenPlainHttp: true })).toBe(false);
		expect(canConfirm({ ...hidden, hiddenPlainHttp: true, plainHttpOk: true })).toBe(true);
	});
	it('sends only the fields for the chosen mode and trims values', () => {
		for (const mode of ['off', 'claude'] as const) expect(formBody(state({ mode }))).toEqual({ mode });
		expect(formBody(state({ url: ' https://models.example.test/v1 ', model: ' example-model ', plainHttpOk: true })))
			.toEqual({ mode: 'local', url: 'https://models.example.test/v1', model: 'example-model', plain_http_ok: false });
		expect(formBody(state({ mode: 'auto', url: 'http://192.0.2.1/v1', plainHttpOk: true })))
			.toEqual({ mode: 'auto', url: 'http://192.0.2.1/v1', model: 'example-model', plain_http_ok: true });
	});
	it('uses only the disclosure supplied by the server', () => {
		const served = { off: ['Off text'], local: ['Local text'], auto: [], claude: ['Claude text'] };
		expect(whatIsSent('local', served)).toEqual(['Local text']);
		expect(whatIsSent(null, served)).toEqual([]);
		expect(whatIsSent('local', undefined)).toEqual([]);
		expect(whatIsSent('auto', served)).toEqual([]);
	});
});

describe('HTTP address rules', () => {
	it.each(['http://models.example.test', 'http://192.0.2.1', 'http://127.example.test', 'http://100.64.example.test',
		'http://100.63.255.255', 'http://100.128.0.0', 'http://[fd7a:115c:a1e1::1]', 'http://[::ffff:c000:201]',
		'http://[fe80::1%25eth0]:8000/v1', 'http://127.1', 'http://2130706433', 'http://localhost.example.test', 'http://localhost.'])('requires consent for %s', (url) => {
		expect(needsPlainHttpYes(url)).toBe(true);
	});
	it.each(['https://models.example.test', 'http://localhost', 'http://127.0.0.1', 'http://127.255.255.255',
		'http://[::1]', 'http://[0:0:0:0:0:0:0:1]', 'http://[::ffff:127.0.0.1]', 'http://[::ffff:7fff:ffff]',
		'http://100.64.0.0', 'http://100.127.255.255', 'http://[::ffff:6440:1]', 'http://[fd7a:115c:a1e0::1]'])('does not require consent for %s', (url) => {
		expect(needsPlainHttpYes(url)).toBe(false);
	});
	it.each(['', 'not an address', 'http://[invalid', 'http://example.test:99999', 'ftp://example.test',
		'http://example.test/path with spaces', 'http://example.test?query', 'http://example.test#fragment',
		'http://user@example.test', 'http://example.test:', 'http://example.test:0', 'http://example.test\\path'])('leaves invalid addresses to the server: %s', (url) => {
		expect(needsPlainHttpYes(url)).toBe(false);
	});
});

describe('errors', () => {
	it('an unreachable server shows its error', () => {
		expect(connectionProblem({ mode: 'local', reachable: false, error: 'Model is unavailable' })).toBe('Model is unavailable');
		expect(connectionProblem({ mode: 'local', reachable: false, error: '' })).toBe('The form model could not be reached.');
		for (const reachable of [true, null]) expect(connectionProblem({ mode: 'local', reachable, error: null })).toBeNull();
		expect(connectionProblem({ mode: 'off', reachable: false, error: 'Ignored' })).toBeNull();
	});
	it('extracts readable API details without exposing other response bodies', () => {
		expect(errorText(new ApiError(422, JSON.stringify({ detail: 'Choose a model' })))).toBe('Choose a model');
		expect(errorText(new ApiError(422, JSON.stringify({ detail: [{ msg: 'Invalid' }] })))).toBe('Some fields are not valid.');
		for (const body of ['not JSON', '{}', '{"detail":{}}']) expect(errorText(new ApiError(500, body))).toBe('The request failed. Please try again.');
		expect(errorText(new Error('Failed to fetch'))).toBe('Failed to fetch');
		expect(errorText(new TypeError('Failed to fetch'))).toMatch(/does not answer/);
		expect(errorText(null)).toBe('The request failed. Please try again.');
	});
});

describe('model choice', () => {
	it('keeps the saved id, preselects the only one and never guesses among several', () => {
		expect(pickModel(['a', 'b'], 'b')).toBe('b');
		expect(pickModel(['/models/a.gguf'], 'a')).toBe('/models/a.gguf');
		expect(pickModel(['a', 'b'], 'wrong')).toBe('');
	});
});
