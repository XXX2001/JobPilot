import { describe, expect, it } from 'vitest';
import type { Application } from '$lib/types/api';
import { notConfirmed, proofText, replyOf, sentCounts, sentRows, unsentWord, webLink } from './sentList';

const app = (id: number, status: string, more: Partial<Application> = {}): Application => ({
	id,
	status,
	method: 'auto',
	created_at: '2027-01-01T00:00:00',
	...more
});
/** A time of the owner's clock, as the server writes it: UTC without a zone. */
const local = (day: number, hour: number) =>
	new Date(2027, 0, day, hour).toISOString().replace('Z', '');
const event = (event_type: string, event_date: string) => ({
	id: 1,
	application_id: 1,
	event_type,
	event_date
});

describe('sent list', () => {
	it('holds what reached an employer, newest first; the unverified stand apart', () => {
		const rows = [
			app(1, 'applied', { applied_at: '2027-01-02T08:00:00' }),
			app(2, 'rejected', { applied_at: '2027-01-03T08:00:00' }),
			app(3, 'awaiting_submission'),
			app(4, 'cancelled'),
			app(5, 'failed'),
			app(6, 'pending'),
			app(7, 'needs_verification'),
			app(8, 'interview', { created_at: '2027-01-04T00:00:00' }),
			app(9, 'offer', { applied_at: '2027-01-01T08:00:00' })
		];
		expect(sentRows(rows).map((row) => row.id)).toEqual([8, 2, 1, 9]);
		expect(notConfirmed(rows).map((row) => row.id)).toEqual([3, 6, 7]);
		expect(['awaiting_submission', 'pending', 'needs_verification', 'cancelled', 'failed'].map(unsentWord)).toEqual(
			['Prepared', 'Started', 'Tried', 'Stopped', 'Stopped']
		);
	});

	it('counts today from local midnight and the week as seven days', () => {
		const now = new Date(2027, 0, 10, 0, 30);
		const rows = [
			app(1, 'applied', { applied_at: local(10, 0) }),
			app(2, 'applied', { applied_at: local(9, 23) }),
			app(3, 'rejected', { applied_at: local(3, 1) }),
			app(4, 'applied', { applied_at: local(2, 23) }),
			app(5, 'interview'),
			app(6, 'needs_verification', { applied_at: local(10, 0) })
		];
		expect(sentCounts(rows, now)).toEqual({ today: 1, week: 3, all: 5, replies: 2 });
	});

	it('says how the sending is known', () => {
		expect(proofText(app(1, 'applied', { confirmation_source: 'user' }))).toBe('Confirmed by you');
		expect(
			proofText(
				app(1, 'applied', { confirmation_source: 'destination', confirmation_evidence: 'Thanks' })
			)
		).toBe('The site: Thanks');
		expect(proofText(app(1, 'applied', { confirmation_source: 'legacy_unknown' }))).toBe('None');
	});

	it('gives the latest answer with its date', () => {
		const noted = [event('interview', '2027-01-06T09:00:00')];
		// Taken back: the card is on "Applied" again.
		expect(replyOf(app(1, 'applied', { events: noted }))).toBeNull();
		const mail = { reply_at: '2027-01-05T09:00:00', reply_category: 'rejection' };
		expect(replyOf(app(1, 'applied', mail))).toEqual({
			text: 'Mail looks like a rejection',
			chip: 'Maybe rejected',
			date: mail.reply_at,
			counted: true
		});
		expect(replyOf(app(1, 'interview', { ...mail, events: noted }))?.date).toBe(
			'2027-01-06T09:00:00'
		);
		const later = { ...mail, reply_at: '2027-01-20T09:00:00', events: noted };
		expect(replyOf(app(1, 'interview', later))?.text).toBe('Mail looks like a rejection');
		expect(replyOf(app(1, 'offer', mail))?.date).toBeNull();
		expect(replyOf(app(1, 'rejected', mail))?.date).toBe(mail.reply_at);
		const unsorted = app(1, 'applied', { reply_at: mail.reply_at, reply_category: 'unknown' });
		expect(replyOf(unsorted)).toMatchObject({ text: 'A mail arrived', chip: 'Mail', counted: false });
		expect(sentCounts([unsorted]).replies).toBe(0);
	});

	it('links only to a web address', () => {
		expect(webLink('https://example.com/j/1')).toBe('https://example.com/j/1');
		expect(webLink('javascript:alert(1)')).toBeNull();
		expect(webLink(null)).toBeNull();
	});
});
