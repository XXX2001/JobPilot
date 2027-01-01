import { describe, expect, it } from 'vitest';
import type { PrepareRequest } from '$lib/types/assist';
import { waitingForOwner } from './todayLoop';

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
			'1 form stopped: say if it was sent /queue'
		]);
	});

	it('counts an application once, and keeps what only the tracker knows', () => {
		expect(lines([form({})], [pending(1)])).toEqual(['1 form is filled: check it and send it /queue']);
		expect(lines([form({})], [pending(3)])[1]).toBe('2 applications: say if you sent them /tracker');
		expect(lines([], [pending(1)])).toEqual(['1 application: say if you sent it /tracker']);
	});

	it('leads an expired login to its section, and keeps the words of a kind it does not know', () => {
		expect(lines([], [{ kind: 'broken_session', count: 1, label: '1 site login expired', href: '/settings' }]))
			.toEqual(['1 site login has expired /settings?tab=sites']);
		expect(lines([], [{ kind: 'new', count: 2, label: '2 other things', href: '/x' }])).toEqual(['2 other things /x']);
		expect(lines([], [])).toEqual([]);
	});
});
