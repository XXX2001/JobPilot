import { describe, expect, it } from 'vitest';
import { clock, dateTime, serverDate, shortDate } from './dates';

/** A time of the owner's clock, as the server writes it: UTC without a zone. */
const local = (...at: [number, number, number, number, number]) =>
	new Date(...at).toISOString().replace('Z', '');

describe('dates', () => {
	it('reads a server time as UTC unless it says otherwise', () => {
		expect(serverDate('2027-01-01T10:00:00').toISOString()).toBe('2027-01-01T10:00:00.000Z');
		expect(serverDate('2027-01-01T10:00:00+02:00').toISOString()).toBe('2027-01-01T08:00:00.000Z');
	});

	it('has one short form and one long form, with a clock of 24 hours', () => {
		expect(shortDate(local(2026, 11, 30, 18, 36))).toBe('30 Dec');
		expect(dateTime(local(2026, 11, 31, 18, 6))).toBe('31 Dec 2026, 18:06');
		expect(clock(new Date(2027, 0, 1, 7, 43))).toBe('07:43');
	});
});
