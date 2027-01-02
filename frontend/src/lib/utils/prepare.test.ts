import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '$lib/api';
import type { QueueMatch } from '$lib/types/api';
import type { PrepareRequest } from '$lib/types/assist';

import {
	atMostEvery,
	briefReason,
	errorBody,
	formLists,
	groupRequests,
	knownAnswers,
	linkFailed,
	linkProblem,
	localTime,
	needsLink,
	newAnswers,
	reasonText,
	refreshDelay,
	shortlist,
	traceLine,
	endedAutomatically
} from './prepare';

function request(over: Partial<PrepareRequest> = {}): PrepareRequest {
	return {
		id: 1,
		job_match_id: 11,
		job_id: 11,
		title: 'Robotics engineer',
		company: 'Invented Robotics',
		apply_url: 'https://jobs.example/1',
		host: 'jobs.example',
		status: 'needs_owner',
		waiting_for: null,
		reason: null,
		model: null,
		steps: 0,
		seconds: 0,
		requested_at: '2026-12-28T08:00:00',
		started_at: null,
		finished_at: null,
		application_id: 5,
		application_status: 'awaiting_submission',
		auto_picked: false,
		accepted_terms: [],
		questions: [],
		answers: [],
		...over
	};
}

function match(id: number, over: Partial<QueueMatch> = {}): QueueMatch {
	return {
		id,
		job_id: id,
		score: 50,
		status: 'new',
		matched_at: '2026-12-28T08:00:00',
		job: { id, title: `Job ${id}`, company: 'Example', url: `https://jobs.example/${id}` },
		...over
	};
}
const ids = (rows: QueueMatch[]) => rows.map((m) => m.id);

describe('groupRequests', () => {
	it('puts each request in the group that says what the owner does', () => {
		const groups = groupRequests([
			request({ id: 1, status: 'queued' }),
			request({ id: 2, status: 'filling' }),
			request({ id: 3, status: 'ready' }),
			request({ id: 4 }),
			request({ id: 5, waiting_for: 'signin' }),
			request({ id: 6, waiting_for: 'captcha' }),
			request({ id: 7, status: 'failed' }),
			request({ id: 8, status: 'closed' }),
			request({ id: 9, status: 'failed', auto_picked: true })
		]);
		const by = Object.fromEntries(
			Object.entries(groups).map(([name, rows]: [string, PrepareRequest[]]) => [
				name,
				rows.map((r) => r.id)
			])
		);
		// The form being filled comes before those that wait for their turn.
		expect(by).toEqual({ ready: [3], questions: [4], signin: [5, 6], working: [2, 1], failed: [7], ended: [9] });
	});
});

describe('answers', () => {
	it('separates the new answers from the known ones, which are folded', () => {
		const answers = [
			{ question: 'First name', value: 'Mira', new: false, written: false },
			{ question: 'Why us?', value: 'Robots.', new: true, written: true }
		];
		expect(newAnswers(request({ answers })).map((a) => a.question)).toEqual(['Why us?']);
		expect(knownAnswers(request({ answers })).map((a) => a.question)).toEqual(['First name']);
	});
});

describe('needsLink', () => {
	const off = { linkedin: false, indeed: false };
	it('asks for the employer link of a LinkedIn or Indeed job before Prepare', () => {
		expect(needsLink('https://www.linkedin.com/jobs/view/1', off)).toBe(true);
		expect(needsLink('https://fr.indeed.com/viewjob?jk=1', off)).toBe(true);
		expect(needsLink('https://www.welcometothejungle.com/fr/jobs/1', { linkedin: true })).toBe(true);
		expect(needsLink('https://www.welcometothejungle.com/fr/jobs/1', { wttj: true })).toBe(false);
		expect(needsLink('', off)).toBe(true);
		expect(needsLink('https://boards.greenhouse.io/example/jobs/1', off)).toBe(false);
	});
	it('does not ask for a site the owner switched on, nor guess while that is unknown', () => {
		expect(needsLink('https://www.linkedin.com/jobs/view/1', { linkedin: true })).toBe(false);
		expect(needsLink('https://www.linkedin.com/jobs/view/1', null)).toBe(false);
	});
	it('says what is wrong with a pasted link', () => {
		expect(linkProblem('', off)).toMatch(/Paste/);
		expect(linkProblem('jobs.example/1', off)).toMatch(/https/);
		expect(linkProblem('https://', off)).toMatch(/https/);
		expect(linkProblem('https://linkedin.com/jobs/1', off)).toMatch(/LinkedIn/);
		expect(linkProblem(' https://jobs.example/1 ', off)).toBe('');
	});
	it('takes the employer of that name on another recruiting site', () => {
		expect(linkProblem('https://indeed.recruitee.com/o/engineer', off)).toBe('');
		expect(linkProblem('https://linkedin.greenhouse.io/1', off)).toBe('');
		expect(linkProblem('https://indeed.co.uk/viewjob', off)).toMatch(/Indeed/);
	});
});

describe('shortlist', () => {
	const rows = [
		match(1, { triage: 'skip', score: 95 }),
		match(2, { score: 85 }),
		match(3, { triage: 'apply', score: 61 }),
		match(4, { triage: 'title_only', score: 90 }),
		match(5, { score: 70, provisional: true }),
		match(6, { triage: 'maybe', score: 40 }),
		match(7, { triage: 'closed', score: 99 }),
		match(8, { score: 20 }),
		match(9, { triage: 'apply', score: 90 })
	];
	it('has the order of /api/today: the judgement first, then the score', () => {
		const list = shortlist(rows, { skipsMayHide: false, taken: new Set() });
		expect(ids(list.apply)).toEqual([9, 2, 3]);
		expect(ids(list.maybe)).toEqual([4, 5, 6]);
		expect(ids(list.skip)).toEqual([1, 8]);
		expect(ids(list.hidden)).toEqual([7]);
	});
	it('keeps skipped jobs visible until the report allows hiding them', () => {
		const list = shortlist(rows, { skipsMayHide: true, taken: new Set() });
		// Job 8 has a low score but nobody has read its posting: it is no "skip".
		expect(ids(list.skip)).toEqual([8]);
		expect(ids(list.hidden)).toEqual([1, 7]);
	});
	it("follows the owner's correction", () => {
		const corrected = [
			match(1, { triage: 'skip', owner_label: 'want' }),
			match(2, { triage: 'apply', owner_label: 'reject' })
		];
		const list = shortlist(corrected, { skipsMayHide: true, taken: new Set() });
		expect(ids(list.maybe)).toEqual([1]);
		expect(ids(list.hidden)).toEqual([2]);
	});
	it('leaves out the jobs that are being prepared', () => {
		const list = shortlist(rows, { skipsMayHide: false, taken: new Set([9, 3]) });
		expect(ids(list.apply)).toEqual([2]);
	});
	it('shows a job found by two searches once, and not at all while it is prepared', () => {
		const twins = [
			match(1, { job_id: 7, score: 60, triage: 'apply' }),
			match(2, { job_id: 7, score: 80, triage: 'apply' })
		];
		expect(ids(shortlist(twins, { skipsMayHide: false, taken: new Set() }).apply)).toEqual([2]);
		expect(ids(shortlist(twins, { skipsMayHide: false, taken: new Set([7]) }).apply)).toEqual([]);
	});
});

describe('traceLine', () => {
	it('says what a step did, without any value', () => {
		expect(
			traceLine({ n: 2, t: '', kind: 'fill', target: 'First name *', result: 'ok', value_len: 4, model: 'local', model_s: 3.35, prompt_tokens: 800, answer_tokens: 40, pace_s: 1.2, page_changed: true })
		).toBe('Typed into First name * (4 characters; local 3.4 s, 800+40 tokens; paused 1.2 s)');
		expect(traceLine({ n: 3, t: '', kind: 'scroll', target: 'Scroll up', result: 'ok', page_changed: false })).toBe(
			'Scrolled Scroll up (the page did not change)'
		);
		expect(traceLine({ n: 9, t: '', kind: 'stop', target: '', result: 'no progress: 4 steps changed neither the page nor the form' })).toBe(
			'Stopped: no progress: 4 steps changed neither the page nor the form'
		);
	});
});

describe('reasonText', () => {
	const reason =
		'Finish the form in the open tab: still open: City; questions for you: Start date?, Why us?; ' +
		'press "Next". Left empty (optional): Fax. Filled: Name. Generated answers: none. ' +
		'Chosen: Country: France. Left for you: none. Filled by the site: none. ' +
		'New answers to check: Why us?: Robots.';
	const questions = [{ id: 1, question: 'Start date?', options: [], kind: 'fact' as const }];
	it('leaves out the questions listed below it, names the others, and folds what was filled', () => {
		expect(reasonText(request({ reason, questions }))).toEqual({
			text: 'Finish the form in the open tab: still open: City; questions for you: Why us?; press "Next". Left empty (optional): Fax.',
			details: 'Filled: Name. Chosen: Country: France.'
		});
	});
	it('names the questions again once none is listed', () => {
		expect(reasonText(request({ reason })).text).toContain('questions for you: Start date?, Why us?');
	});
	it('needs no colon when the questions were all there was', () => {
		const only = 'Finish the form in the open tab: questions for you: Start date?. Filled: Name.';
		expect(reasonText(request({ reason: only, questions })).text).toBe(
			'Finish the form in the open tab.'
		);
	});
	it('names what is left when nothing else does', () => {
		const left =
			'Review the open tab and submit manually when ready. Filled: Name. Generated answers: none. ' +
			'Chosen: none. Left for you: I accept the terms, Start date?. Filled by the site: none. ' +
			'New answers to check: none.';
		expect(reasonText(request({ reason: left, questions }))).toEqual({
			text: 'Review the open tab and submit manually when ready. Left for you: I accept the terms.',
			details: 'Filled: Name.'
		});
	});
	it('keeps what the page said in a dialog', () => {
		const said = `${reason} The page showed: Your session ends in 5 minutes.`;
		expect(reasonText(request({ reason: said, questions })).text).toMatch(
			/\(optional\): Fax\. The page showed: Your session ends in 5 minutes\.$/
		);
		expect(reasonText(request({ reason: 'Stopped. The page showed: Error 5.' })).text).toBe(
			'Stopped. The page showed: Error 5.'
		);
	});
	it('knows when another link is the way on', () => {
		const paste = "This page belongs to LinkedIn. Paste the employer's application link.";
		expect(linkFailed(request({ reason: paste }))).toBe(true);
		expect(linkFailed(request({ reason: 'The page did not load.' }))).toBe(false);
	});
	it('explains an interrupted form', () => {
		expect(reasonText(request({ reason: 'interrupted' })).text).toMatch(/stopped in the middle/);
	});
	it('leaves any other message alone', () => {
		expect(reasonText(request({ reason: 'No CV is configured.' }))).toEqual({
			text: 'No CV is configured.',
			details: ''
		});
	});
});

describe('forms that are not in line', () => {
	const failed = (id: number, over: Partial<PrepareRequest>) =>
		request({ id, status: 'failed', application_status: 'cancelled', ...over });
	const lists = (...rows: PrepareRequest[]) => {
		const { open, doubtful, notSent } = formLists(groupRequests(rows));
		return [open, doubtful, notSent].map((list) => list.map((row) => row.id));
	};

	it('never calls a form "not sent" that may have been sent, whoever started it', () => {
		expect(
			lists(
				failed(1, { auto_picked: true, application_status: 'needs_verification' }),
				failed(2, { application_status: 'awaiting_submission' }),
				failed(3, { application_status: 'pending' }),
				failed(4, { auto_picked: true }),
				failed(5, { application_id: null, application_status: null }),
				request({ id: 6, status: 'ready' }),
				request({ id: 7, status: 'queued' })
			)
		).toEqual([[6], [2, 3, 1], [5, 4]]);
	});

	it('lists what was not sent with the latest first, also across the two kinds', () => {
		expect(
			lists(
				failed(1, { finished_at: '2026-12-30T10:00:00' }),
				failed(2, { auto_picked: true, finished_at: '2026-12-31T10:00:00' }),
				failed(3, { auto_picked: true, finished_at: '2027-01-01T10:00:00' })
			)[2]
		).toEqual([3, 2, 1]);
	});

	it('gives the reason in a few words, without the words of the list', () => {
		expect(briefReason(request({ reason: 'Not sent: the form was left open.' }))).toBe('The form was left open');
		expect(briefReason(request({ reason: 'The form model stopped: DONE. The tab stays open.' }))).toBe('The form model stopped');
		expect(briefReason(request({ reason: 'x'.repeat(90) }))).toHaveLength(69);
		expect(briefReason(request())).toBe('');
	});

	it('keeps automatic outcomes in history for both kinds of pick', () => {
		expect(endedAutomatically(request({ status: 'failed', auto_picked: true }))).toBe(true);
		expect(endedAutomatically(request({ status: 'failed', unattended: true, reason: 'Chrome was unavailable.' }))).toBe(true);
		expect(endedAutomatically(request({ status: 'failed', reason: 'Not sent: no answer.' }))).toBe(true);
		expect(endedAutomatically(request({ status: 'failed', reason: 'A problem with Chrome.' }))).toBe(false);
	});
});

describe('localTime', () => {
	const now = new Date('2026-12-28T10:00:00Z');
	const clock = (date: string) =>
		new Date(date).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });
	it('reads a time without zone as UTC', () => {
		expect(localTime('2026-12-28T10:20:00', now)).toBe(clock('2026-12-28T10:20:00Z'));
		expect(localTime('2026-12-28T10:20:00Z', now)).toBe(clock('2026-12-28T10:20:00Z'));
	});
	it('names the day when it is another one', () => {
		const text = localTime('2026-12-30T10:20:00', now);
		expect(text).toContain(clock('2026-12-30T10:20:00Z'));
		expect(text.length).toBeGreaterThan(clock('2026-12-30T10:20:00Z').length);
	});
});

describe('errorBody', () => {
	it('reads the parts of a refusal', () => {
		const body = { detail: 'Paste it.', match_ids: [3], needs_link: true };
		expect(errorBody(new ApiError(409, JSON.stringify(body)))).toEqual(body);
	});
	it('is empty for anything else', () => {
		expect(errorBody(new ApiError(502, '<html>'))).toEqual({});
		expect(errorBody(new Error('offline'))).toEqual({});
	});
});

describe('refreshDelay', () => {
	it('refreshes only while something is queued or filling', () => {
		expect(refreshDelay([request({ status: 'ready' })])).toBeNull();
		expect(refreshDelay([])).toBeNull();
		const queued = refreshDelay([request({ status: 'queued' })])!;
		expect(refreshDelay([request({ status: 'filling' })])!).toBeLessThan(queued);
	});
});

describe('atMostEvery', () => {
	beforeEach(() => void vi.useFakeTimers());
	afterEach(() => void vi.useRealTimers());
	it('runs at once, then once more at the end of the pause, however often it is asked', () => {
		const run = vi.fn();
		const gate = atMostEvery(10_000, run);
		gate.ask();
		gate.ask();
		vi.advanceTimersByTime(4_000);
		gate.ask();
		expect(run).toHaveBeenCalledTimes(1);
		vi.advanceTimersByTime(6_000);
		expect(run).toHaveBeenCalledTimes(2);
		vi.advanceTimersByTime(60_000);
		expect(run).toHaveBeenCalledTimes(2);
		gate.ask();
		expect(run).toHaveBeenCalledTimes(3);
	});
	it('stops when the page goes away', () => {
		const run = vi.fn();
		const gate = atMostEvery(10_000, run);
		gate.ask();
		gate.ask();
		gate.stop();
		vi.advanceTimersByTime(60_000);
		expect(run).toHaveBeenCalledTimes(1);
	});
});
