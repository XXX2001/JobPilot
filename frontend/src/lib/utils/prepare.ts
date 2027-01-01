/** The prepare queue and the shortlist: what goes where, without any page or network. */

import { ApiError } from '$lib/api';
import type { QueueMatch } from '$lib/types/api';
import type { PrepareAnswer, PrepareRequest, SignedInSites, TraceStep } from '$lib/types/assist';
import { clock, serverDate } from './dates';
import { needsUserAction } from './trackerColumns';

// ── The forms ────────────────────────────────────────────────────────────────

export interface RequestGroups {
	ready: PrepareRequest[];
	questions: PrepareRequest[];
	/** A sign-in or a CAPTCHA comes before the form. */
	signin: PrepareRequest[];
	working: PrepareRequest[];
	/** A form of the owner that stopped. */
	failed: PrepareRequest[];
	/** A form that JobPilot picked and ended without sending it: nothing is asked about it. */
	ended: PrepareRequest[];
}

export function groupRequests(requests: PrepareRequest[]): RequestGroups {
	const groups: RequestGroups = { ready: [], questions: [], signin: [], working: [], failed: [], ended: [] };
	for (const request of requests) {
		if (request.waiting_for) groups.signin.push(request);
		else if (request.status === 'ready') groups.ready.push(request);
		else if (request.status === 'needs_owner') groups.questions.push(request);
		else if (request.status === 'filling') groups.working.unshift(request);
		else if (request.status === 'queued') groups.working.push(request);
		else if (request.status === 'failed') groups[request.auto_picked ? 'ended' : 'failed'].push(request);
	}
	return groups;
}

/** Nobody but the owner can know whether this form was sent. */
export const notConfirmed = (request: PrepareRequest): boolean =>
	request.application_id !== null && needsUserAction(request.application_status ?? '');

export interface FormLists {
	/** Filled forms whose tab is open. */
	open: PrepareRequest[];
	/** Forms that stopped and may have been sent, the latest first. */
	doubtful: PrepareRequest[];
	/** Forms that ended without being sent, the latest first. */
	notSent: PrepareRequest[];
}

/** The forms that are not in line, by what is known of them and not by who started them. */
export function formLists(groups: RequestGroups): FormLists {
	const rows = [...groups.ready, ...groups.questions, ...groups.signin, ...groups.failed, ...groups.ended];
	const at = (row: PrepareRequest) => serverDate(row.finished_at ?? row.requested_at).getTime();
	const stopped = rows.filter((row) => row.status === 'failed').sort((a, b) => at(b) - at(a));
	return {
		open: rows.filter((row) => row.status !== 'failed'),
		doubtful: stopped.filter(notConfirmed),
		notSent: stopped.filter((row) => !notConfirmed(row))
	};
}

export const newAnswers = (request: PrepareRequest): PrepareAnswer[] =>
	request.answers.filter((answer) => answer.new);
export const knownAnswers = (request: PrepareRequest): PrepareAnswer[] =>
	request.answers.filter((answer) => !answer.new);

const KINDS: Record<string, string> = {
	fill: 'Typed into',
	select: 'Chose in',
	click: 'Pressed',
	scroll: 'Scrolled',
	wait: 'Waited',
	upload: 'Attached',
	write: 'Wrote a text for',
	ask: 'No answer for',
	leave: 'Left empty',
	check: 'Checked the form',
	owner: 'Waited for you',
	cv: 'CV',
	stop: 'Stopped',
	end: 'End'
};

/** One step of a form in words: what it did, to what, and what the model took for it. */
export function traceLine(step: TraceStep): string {
	const head = [KINDS[step.kind] ?? step.kind, step.target].filter(Boolean).join(' ');
	const said = step.result && step.result !== 'ok' ? `: ${step.result}` : '';
	const notes: string[] = [];
	if (step.value_len != null) notes.push(`${step.value_len} characters`);
	if (step.model) {
		const tokens =
			step.answer_tokens != null ? `, ${step.prompt_tokens ?? '?'}+${step.answer_tokens} tokens` : '';
		notes.push(`${step.model}${step.model_s != null ? ` ${step.model_s.toFixed(1)} s` : ''}${tokens}`);
	}
	if (step.pace_s) notes.push(`paused ${step.pace_s.toFixed(1)} s`);
	if (step.page_changed === false) notes.push('the page did not change');
	return `${head}${said}${notes.length ? ` (${notes.join('; ')})` : ''}`;
}

const QUESTIONS = 'questions for you: ';

/**
 * The runner writes one long message (`_owner_message` and `_summary` in harness/runner.py), and
 * after it what the page said in its own dialogs. `text` is what is left to do; `details` lists
 * what was filled, for whoever wants to read it.
 */
export function reasonText(request: PrepareRequest): { text: string; details: string } {
	if (request.reason === 'interrupted') {
		return { text: 'JobPilot was stopped in the middle of this form.', details: '' };
	}
	const [, message = '', dialog = ''] =
		(request.reason ?? '').match(/^(.*?)(?:(?:^|\s)(The page showed: .*))?$/s) ?? [];
	const [, head = '', rest = ''] = message.match(/^(.*?)(?:(?:^|\s)(Filled: .*))?$/s) ?? [];
	let text = head.trim();
	const listed = request.questions.map((question) => question.question);
	const start = text.indexOf(QUESTIONS);
	if (listed.length && start >= 0) {
		// Those listed under the message have a field there. The others are named nowhere else.
		const after = text.slice(start + QUESTIONS.length);
		const found = after.search(/; press "|\. Left empty \(optional\): |\.$/);
		const end = found < 0 ? after.length : found;
		const others = [...listed]
			.sort((one, other) => other.length - one.length)
			.reduce((names, question) => names.replace(question, ''), after.slice(0, end))
			.split(', ')
			.filter((name) => name.trim());
		text =
			text.slice(0, start) + (others.length ? QUESTIONS + others.join(', ') : '') + after.slice(end);
		text = text.replace(/[:;] (?=[.;])/g, '').replace(/[:;]\s*$/, '.').replace(/tab;/, 'tab:');
	}
	const [, left = ''] = rest.match(/Left for you: (.*?)\. Filled by the site: /s) ?? [];
	const more = left
		.split(', ')
		.filter((name) => name && name !== 'none' && !head.includes(name))
		.filter((name) => !listed.some((question) => question.includes(name)));
	if (more.length) text += ` Left for you: ${more.join(', ')}.`;
	const details = rest
		.replace(/\s*New answers to check: .*$/s, '')
		.replace(/Left for you: .*?\. (?=Filled by the site: )/s, '')
		.replace(/(?:Filled|Generated answers|Chosen|Filled by the site): none\.\s*/g, '');
	return { text: [text, dialog].filter(Boolean).join(' ').trim(), details: details.trim() };
}

/** The reason in a few words, for a closed row. */
export function briefReason(request: PrepareRequest): string {
	const { text } = reasonText(request);
	// "Not sent" is what the list says already.
	const said = text.replace(/^Not sent:\s*/, '');
	const first = said === text ? (text.split(/(?<=[.:;])\s/)[0] ?? '') : said;
	const words = first.replace(/[.:;]$/, '');
	const brief = words.charAt(0).toUpperCase() + words.slice(1);
	return brief.length > 70 ? `${brief.slice(0, 68).trimEnd()}…` : brief;
}

/** A form that JobPilot picked and did not send gets one more try; a closed job or a form of the owner does not. */
export const triedAgain = (request: PrepareRequest): boolean =>
	request.auto_picked && /^Not sent\b/.test(request.reason ?? '');

/** Whether another application link is the way on, so that its field is open at once. */
export const linkFailed = (request: PrepareRequest): boolean =>
	/application link/.test(request.reason ?? '');

/** Milliseconds until the next look at the queue, or null when nothing moves by itself. */
export function refreshDelay(requests: PrepareRequest[]): number | null {
	if (requests.some((request) => request.status === 'filling')) return 4_000;
	return requests.some((request) => request.status === 'queued') ? 10_000 : null;
}

/** Run at once, then at most every `ms`: what is asked in the pause runs once, at its end. */
export function atMostEvery(ms: number, run: () => void): { ask: () => void; stop: () => void } {
	let timer: ReturnType<typeof setTimeout> | null = null;
	let asked = false;
	function start() {
		asked = false;
		timer = setTimeout(() => {
			timer = null;
			if (asked) start();
		}, ms);
		run();
	}
	return {
		ask: () => {
			if (timer) asked = true;
			else start();
		},
		stop: () => {
			if (timer) clearTimeout(timer);
			timer = null;
		}
	};
}

// ── Links ────────────────────────────────────────────────────────────────────

/** Whether *name* is the site itself (`fr.indeed.com`), not a customer (`indeed.recruitee.com`). */
function isSite(host: string, name: string): boolean {
	const labels = host.split('.');
	const suffix = labels.slice(labels.lastIndexOf(name) + 1);
	return labels.includes(name) && (suffix.length === 1 || (suffix.length === 2 && suffix[0].length <= 3));
}

/**
 * The site JobPilot opens only when the owner switched it on. The server has the full rule
 * (applier/site_policy.py) and decides about every address that is not named here.
 */
function closedSite(url: URL, sites: SignedInSites | null): string | null {
	const host = url.hostname.toLowerCase();
	// Not known yet: the server decides.
	if (!sites) return null;
	if (isSite(host, 'welcometothejungle') || isSite(host, 'wttj')) {
		return sites.wttj ? null : 'Welcome to the Jungle';
	}
	if (isSite(host, 'linkedin') || host === 'lnkd.in' || host.endsWith('.lnkd.in')) {
		return sites.linkedin ? null : 'LinkedIn';
	}
	return isSite(host, 'indeed') && !sites.indeed ? 'Indeed' : null;
}

function parse(url: string): URL | null {
	try {
		const parsed = new URL(url.trim());
		return /^https?:$/.test(parsed.protocol) && parsed.hostname ? parsed : null;
	} catch {
		return null;
	}
}

/** Whether the owner must paste the employer's link before this job can be prepared. */
export function needsLink(url: string, sites: SignedInSites | null): boolean {
	const parsed = parse(url);
	return !parsed || closedSite(parsed, sites) !== null;
}

/** What is wrong with a pasted link; empty when it can be tried. */
export function linkProblem(text: string, sites: SignedInSites | null): string {
	if (!text.trim()) return "Paste the employer's application link.";
	const parsed = parse(text);
	if (!parsed) return 'This is not a link. It starts with https://';
	const site = closedSite(parsed, sites);
	return site ? `This link still leads to ${site}. Paste the employer's own link.` : '';
}

// ── The shortlist ────────────────────────────────────────────────────────────

export interface Shortlist {
	apply: QueueMatch[];
	maybe: QueueMatch[];
	skip: QueueMatch[];
	/** Behind a filter: closed postings, jobs the owner refused, and skipped jobs once allowed. */
	hidden: QueueMatch[];
}

/**
 * The groups and the order of `GET /api/today` (backend/api/today.py). A job found by two searches
 * has two matches and is one row. `taken`: the ids of the jobs that are being prepared.
 */
export function shortlist(
	matches: QueueMatch[],
	{ skipsMayHide, taken }: { skipsMayHide: boolean; taken: Set<number> }
): Shortlist {
	const list: Shortlist = { apply: [], maybe: [], skip: [], hidden: [] };
	const seen = new Set(taken);
	for (const match of [...matches].sort((a, b) => b.score - a.score)) {
		if (seen.has(match.job_id)) continue;
		seen.add(match.job_id);
		const { triage, score } = match;
		if (triage === 'closed' || match.owner_label === 'reject') list.hidden.push(match);
		else if (triage === 'skip' && match.owner_label === 'want') list.maybe.push(match);
		else if (triage === 'skip') (skipsMayHide ? list.hidden : list.skip).push(match);
		else if (triage === 'apply' || triage === 'maybe') list[triage].push(match);
		else if (triage === 'title_only' || match.provisional) list.maybe.push(match);
		else list[score >= 80 ? 'apply' : score >= 60 ? 'maybe' : 'skip'].push(match);
	}
	// The order in which the owner reads them: what JobPilot skipped before what is over.
	const rank = (match: QueueMatch) =>
		match.triage === 'closed' ? 2 : match.owner_label === 'reject' ? 1 : 0;
	list.hidden.sort((a, b) => rank(a) - rank(b));
	return list;
}

// ── Words ────────────────────────────────────────────────────────────────────

/** A time of the API, which is UTC and may lack its zone, on the owner's clock. */
export function localTime(iso: string, now = new Date()): string {
	const date = serverDate(iso);
	if (date.toDateString() === now.toDateString()) return clock(date);
	return `${date.toLocaleDateString('en-GB', { weekday: 'long' })} ${clock(date)}`;
}

/** The parts of a refusal that a screen acts on. Its text comes from `errorText`. */
export function errorBody(error: unknown): {
	detail?: string;
	match_ids?: number[];
	needs_link?: boolean;
	can_confirm?: boolean;
} {
	if (!(error instanceof ApiError)) return {};
	try {
		return JSON.parse(error.message.replace(/^API error \d+: /, '')) ?? {};
	} catch {
		return {};
	}
}
