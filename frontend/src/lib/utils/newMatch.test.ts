import { describe, expect, it } from 'vitest';

import type { MatchBrief, NewMatchesSection } from '$lib/types/today';
import { asWSMessage, type NewMatchMsg } from '$lib/types/ws';

import { addNewMatch } from './newMatch';

const NOW = new Date('2026-11-14T09:00:00Z');

function brief(id: number, score: number): MatchBrief {
	return {
		id,
		job_id: id * 10,
		score,
		status: 'new',
		matched_at: '2026-11-14T08:00:00Z',
		job_title: `Job ${id}`,
		company: 'Acme'
	};
}

function section(): NewMatchesSection {
	return {
		since: '2026-11-13T09:00:00Z',
		high_confidence: [brief(1, 90)],
		worth_reviewing: [brief(2, 70)],
		skipped: [brief(3, 40)],
		total: 3
	};
}

function frame(over: Partial<NewMatchMsg> = {}): NewMatchMsg {
	return {
		type: 'new_match',
		match_id: 9,
		job_id: 99,
		title: 'Robotics Engineer',
		company: 'Mirakl',
		location: 'Paris',
		score: 87.4,
		source: 'greenhouse:mirakl',
		posted_at: '2026-11-14T08:30:00',
		url: 'https://example.test/jobs/99',
		...over
	};
}

describe('addNewMatch', () => {
	it('adds a new_match to the first group, in the order of the scores, and bumps the total', () => {
		const before = section();
		const after = addNewMatch(before, frame(), NOW);

		expect(after.high_confidence.map((m) => m.id)).toEqual([1, 9]);
		expect(after.high_confidence[1]).toEqual({
			id: 9,
			job_id: 99,
			score: 87.4,
			status: 'new',
			matched_at: '2026-11-14T09:00:00.000Z',
			job_title: 'Robotics Engineer',
			company: 'Mirakl'
		});
		expect(after.total).toBe(4);
		expect(after.worth_reviewing).toBe(before.worth_reviewing);
		expect(after.since).toBe(before.since);
		// the input is not mutated: Svelte needs a new object to react
		expect(before.high_confidence.map((m) => m.id)).toEqual([1]);
		expect(before.total).toBe(3);
	});

	it('follows the judgement "apply" and not the score, as the Today API does', () => {
		const after = addNewMatch(section(), frame({ score: 41 }), NOW);
		expect(after.high_confidence.map((m) => m.id)).toEqual([1, 9]);
		expect(after.skipped.map((m) => m.id)).toEqual([3]);
	});

	it('moves a match that was listed before the shortlist read it', () => {
		const after = addNewMatch(section(), frame({ match_id: 3, score: 40 }), NOW);
		expect(after.high_confidence.map((m) => m.id)).toEqual([1, 3]);
		expect(after.skipped).toEqual([]);
		expect(after.total).toBe(3);
	});

	it('ignores a match that is already in the first group', () => {
		const once = addNewMatch(section(), frame(), NOW);
		expect(addNewMatch(once, frame(), NOW)).toBe(once);
	});
});

describe('asWSMessage', () => {
	it('accepts a new_match frame', () => {
		expect(asWSMessage(frame())).toEqual(frame());
	});
});
