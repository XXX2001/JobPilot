import { ApiError } from '$lib/api';
import type { FormMode, FormModelInput, FormModelStatus } from '$lib/types/assist';

export interface FormState {
	mode: FormMode | null;
	shownFor: FormMode | null;
	shown: string[];
	url: string;
	keepsHiddenUrl: boolean;
	hiddenPlainHttp: boolean;
	model: string;
	plainHttpOk: boolean;
}

export function whatIsSent(mode: FormMode | null, served: Record<FormMode, string[]> | undefined): string[] {
	return mode ? served?.[mode] ?? [] : [];
}

function privateV4(host: string): boolean {
	if (!/^(?:0|[1-9]\d{0,2})(?:\.(?:0|[1-9]\d{0,2})){3}$/.test(host)) return false;
	const parts = host.split('.').map(Number);
	return parts.every((n) => n <= 255) && (parts[0] === 127 || (parts[0] === 100 && parts[1] >= 64 && parts[1] <= 127));
}

export function needsPlainHttpYes(url: string): boolean {
	url = url.trim();
	if (/[\s\p{C}\\?#]/u.test(url)) return false;
	// URL refuses an IPv6 zone such as %eth0, which the server accepts.
	url = url.replace(/^(https?:\/\/\[[^\]%]*)%[^\]]*\]/i, '$1]');
	try {
		const parsed = new URL(url);
		const authority = url.match(/^https?:\/\/([^/]+)/i)?.[1];
		if (!authority || parsed.protocol !== 'http:' || parsed.username || parsed.password || authority.includes('@') || authority.endsWith(':') || parsed.port === '0') return false;
		// Keep the original IPv4 spelling: URL normalises shorthand and numeric hostnames.
		const host = authority.startsWith('[') ? parsed.hostname : authority.split(':')[0].toLowerCase();
		if (host === 'localhost' || privateV4(host)) return false;
		if (host.startsWith('[')) {
			const text = host.slice(1, -1);
			const halves = text.split('::');
			const left = halves[0] ? halves[0].split(':') : [];
			const right = halves[1] ? halves[1].split(':') : [];
			const words = (halves.length === 2 ? [...left, ...Array(8 - left.length - right.length).fill('0'), ...right] : left).map((w) => parseInt(w, 16));
			if (words.slice(0, 7).every((w) => w === 0) && words[7] === 1) return false;
			if (words[0] === 0xfd7a && words[1] === 0x115c && words[2] === 0xa1e0) return false;
			if (words.slice(0, 5).every((w) => w === 0) && words[5] === 0xffff) {
				return !privateV4([words[6] >> 8, words[6] & 255, words[7] >> 8, words[7] & 255].join('.'));
			}
		}
		return true;
	} catch {
		return false;
	}
}

/** Whether the address in use, typed or kept, needs the second yes. */
export function asksPlainHttp(state: Pick<FormState, 'url' | 'keepsHiddenUrl' | 'hiddenPlainHttp'>): boolean {
	return state.keepsHiddenUrl ? state.hiddenPlainHttp : needsPlainHttpYes(state.url);
}

export function canConfirm(state: FormState): boolean {
	if (!state.mode || state.shownFor !== state.mode || !state.shown.length) return false;
	if (state.mode === 'off' || state.mode === 'claude') return true;
	return Boolean(state.model.trim() && (state.url.trim() || state.keepsHiddenUrl) && (!asksPlainHttp(state) || state.plainHttpOk));
}

export function formBody(state: FormState): FormModelInput {
	if (!state.mode) throw new Error('Choose a form model mode.');
	if (state.mode === 'off' || state.mode === 'claude') return { mode: state.mode };
	return {
		mode: state.mode,
		...(state.keepsHiddenUrl ? {} : { url: state.url.trim() }),
		model: state.model.trim(),
		plain_http_ok: asksPlainHttp(state) && state.plainHttpOk
	};
}

export function connectionProblem(status: Pick<FormModelStatus, 'mode' | 'reachable' | 'error'>): string | null {
	if (status.mode === 'off' || status.reachable !== false) return null;
	return status.error?.trim() || 'The form model could not be reached.';
}

/** The model to preselect among the ids of the server: the saved one, or the only one. */
export function pickModel(models: string[], current: string): string {
	if (models.includes(current)) return current;
	return models.length === 1 ? models[0] : '';
}

export function errorText(error: unknown): string {
	const generic = 'The request failed. Please try again.';
	if (error instanceof ApiError) {
		try {
			const { detail } = JSON.parse(error.message.replace(/^API error \d+: /, ''));
			if (typeof detail === 'string') return detail;
			if (Array.isArray(detail)) return 'Some fields are not valid.';
		} catch { /* Non-JSON errors have no safe detail to show. */ }
		return generic;
	}
	// `fetch` throws a TypeError, worded by the browser, when no answer comes.
	if (error instanceof TypeError) return 'JobPilot does not answer. Check that it is running, then try again.';
	return error instanceof Error ? error.message : generic;
}
