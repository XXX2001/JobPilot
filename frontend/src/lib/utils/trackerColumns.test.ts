import { describe, expect, it } from 'vitest';

import { columnFor, needsUserAction, stateOf } from './trackerColumns';

describe('columnFor (W06: preparation is not an application)', () => {
	it.each([
		['awaiting_submission', 'to_submit'],
		['needs_verification', 'to_submit'],
		['pending', 'to_submit'],
		['applied', 'applied'],
		['interview', 'interview'],
		['offer', 'offer'],
		['rejected', 'rejected'],
		['failed', 'not_submitted'],
		['cancelled', 'not_submitted']
	])('%s → %s', (status, column) => {
		expect(columnFor(status)).toBe(column);
	});

	it('never files an unknown status under Applied', () => {
		expect(columnFor('something_new')).toBe('to_submit');
	});

	it('shows "Heard back" from its event until the owner takes it back', () => {
		const event = (event_type: string) =>
			({ id: 1, application_id: 1, event_type, event_date: '2027-01-01T00:00:00' });
		const shown = (status: string, ...events: string[]) =>
			stateOf({ status, events: events.map(event) });
		expect(shown('applied')).toBe('applied');
		expect(shown('applied', 'applied', 'heard_back', 'note')).toBe('heard_back');
		expect(shown('applied', 'heard_back', 'applied')).toBe('applied');
		expect(shown('interview', 'heard_back')).toBe('interview');
	});

	it('asks "Sent" or "Not sent" for every unresolved row', () => {
		expect(needsUserAction('awaiting_submission')).toBe(true);
		expect(needsUserAction('needs_verification')).toBe(true);
		expect(needsUserAction('pending')).toBe(true);
		expect(needsUserAction('applied')).toBe(false);
		expect(needsUserAction('cancelled')).toBe(false);
	});
});
