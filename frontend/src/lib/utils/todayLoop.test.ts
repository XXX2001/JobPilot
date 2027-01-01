import { describe, expect, it } from 'vitest';
import type { Application, QueueMatch } from '$lib/types/api';
import type { PrepareRequest } from '$lib/types/assist';
import { newToday, sentToday, waitingForOwner } from './todayLoop';

let next = 1;
const form = (over: Partial<PrepareRequest>) =>
	({ status: 'ready', waiting_for: null, application_id: next++, application_status: 'awaiting_submission', questions: [], ...over }) as PrepareRequest;
const pending = (count: number) => ({ kind: 'pending_application', count, label: `${count} applications awaiting submission`, href: '/tracker' });
const lines = (...args: Parameters<typeof waitingForOwner>) =>
	waitingForOwner(...args).map(({ count, text, href }) => `${count} ${text} ${href}`);

describe('waitingForOwner', () => {
	it('says what waits and why', () => {
		expect(
			lines(
				[
					form({}), form({}),
					form({ status: 'needs_owner' }),
					form({ status: 'needs_owner', questions: [{ id: 1, question: 'Notice?', options: [], kind: 'fact' }] }),
					form({ status: 'needs_owner', waiting_for: 'captcha' }),
					form({ status: 'needs_owner', waiting_for: 'signin' }),
					form({ status: 'failed', application_status: 'needs_verification' }),
					form({ status: 'failed', application_status: 'failed' }),
					form({ status: 'filling', application_status: 'pending' })
				],
				[]
			)
		).toEqual([
			'2 forms are filled: check them and send them /queue',
			'1 form needs an answer from you /queue',
			'1 form needs a step from you /queue',
			'1 form waits for a CAPTCHA /queue',
			'1 form waits for you to sign in /queue',
			'1 form stopped and may have been sent /queue'
		]);
	});

	it('counts an application once, and keeps what only the tracker knows', () => {
		expect(lines([form({})], [pending(1)])).toEqual(['1 form is filled: check it and send it /queue']);
		const unrecorded = form({ status: 'failed', application_status: 'pending' });
		expect(lines([unrecorded], [pending(1)])[1]).toBe('1 application is not confirmed as sent /tracker');
		expect(lines([form({})], [pending(3)])[1]).toBe('2 applications are not confirmed as sent /tracker');
		expect(lines([], [pending(1)])).toEqual(['1 application is not confirmed as sent /tracker']);
	});

	it('counts a picked form that may have been sent beside the count of the server, which leaves it out', () => {
		const picked = form({ status: 'failed', auto_picked: true, application_status: 'needs_verification' });
		expect(lines([picked, form({ status: 'failed', auto_picked: true, application_status: 'cancelled' })], [pending(2)])).toEqual([
			'1 form stopped and may have been sent /queue',
			'2 applications are not confirmed as sent /tracker'
		]);
	});

	it('leads an expired login to its section, and keeps the words of a kind it does not know', () => {
		expect(lines([], [{ kind: 'broken_session', count: 1, label: '1 site login expired', href: '/settings' }]))
			.toEqual(['1 site login has expired /settings?tab=sites']);
		expect(lines([], [{ kind: 'new', count: 2, label: '2 other things', href: '/x' }])).toEqual(['2 other things /x']);
		expect(lines([], [])).toEqual([]);
	});
});

describe('the figures of the day', () => {
	it('counts the jobs added since midnight here', () => {
		const now = new Date(2027, 0, 2, 9);
		const at = (date: Date) => ({ matched_at: date.toISOString().replace('Z', '') }) as QueueMatch;
		expect(newToday([at(new Date(2027, 0, 2, 0, 5)), at(new Date(2027, 0, 1, 23, 55))], now)).toBe(1);
	});

	it('counts what was sent in the day of the limit, whoever pressed send', () => {
		const row = (over: Partial<Application>) =>
			({ method: 'auto', status: 'applied', applied_at: '2027-01-01T10:00:00', ...over }) as Application;
		const count = (...rows: Application[]) => sentToday(rows, '2027-01-02T00:00:00+00:00');
		expect(count(row({}), row({ method: 'assisted' }), row({ status: 'interview' }))).toBe(3);
		expect(count(row({ applied_at: '2026-12-31T23:59:00' }), row({ applied_at: null }))).toBe(0);
		expect(count(row({ status: 'pending' }), row({ status: 'cancelled' }), row({ method: 'manual' }))).toBe(0);
	});
});
