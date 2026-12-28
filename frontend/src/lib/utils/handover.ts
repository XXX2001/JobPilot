import type { HandoverKind, PhoneSetting } from '$lib/types/assist';

const WAITS: Record<HandoverKind, string> = {
	captcha: 'A CAPTCHA waits for you',
	signin: 'A sign-in waits for you',
	press: 'A button waits for your press'
};

/** What the form waits for, in the words of the list. */
export const waitsFor = (kind: HandoverKind): string => WAITS[kind] ?? 'The form waits for you';

/** How long the phone link still works. The API's time is UTC and may lack its zone. */
export function linkTime(expiresAt: string, now = new Date()): string {
	const end = new Date(/(?:Z|[+-]\d{2}:\d{2})$/i.test(expiresAt) ? expiresAt : `${expiresAt}Z`);
	const minutes = Math.ceil((end.getTime() - now.getTime()) / 60_000);
	if (!Number.isFinite(minutes) || minutes <= 0) return 'The link has ended.';
	return minutes === 1 ? 'The link works for under a minute.' : `The link works for ${minutes} minutes.`;
}

/**
 * Why the server will refuse this address, or '' when it may be saved. The server decides
 * (`link_problem` in backend/applier/handover.py); this only spares a round trip.
 */
export function addressProblem(address: string): string {
	const text = address.trim();
	if (!text) return '';
	const rule =
		'Use an HTTPS address on your tailnet (a name that ends in .ts.net), or a loopback or Tailscale address, without a path.';
	let parsed: URL;
	try {
		parsed = new URL(text);
	} catch {
		return rule;
	}
	if (/[\s?#\\]/.test(text) || parsed.username || parsed.password) return rule;
	if (parsed.pathname !== '/' && parsed.pathname !== '') return rule;
	const host = parsed.hostname.toLowerCase();
	const parts = host.split('.').map(Number);
	const privateV4 =
		/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) &&
		parts.every((part) => part <= 255) &&
		(parts[0] === 127 || (parts[0] === 100 && parts[1] >= 64 && parts[1] <= 127));
	const privateV6 = host === '[::1]' || host.startsWith('[fd7a:115c:a1e0:');
	if (host === 'localhost' || privateV4 || privateV6) {
		return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? '' : rule;
	}
	// Plain letters only, as typed: another spelling would not be the same host.
	const typed = text.match(/^https:\/\/([^/:]+)/i)?.[1].toLowerCase() ?? '';
	const tailnet = /^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+ts\.net$/;
	return parsed.protocol === 'https:' && tailnet.test(typed) && tailnet.test(host) ? '' : rule;
}

/** One sentence on where a link can be opened. */
export function reach(setting: PhoneSetting): string {
	if (!setting.on) return 'Off. No link is made and the phone page is not served.';
	return setting.address
		? `On. Links start with ${setting.starts_with} and open on a device of your private network.`
		: `On. Links start with ${setting.starts_with} and open on this computer only.`;
}
