import { describe, expect, it } from 'vitest';
import { callsText, count, duration, price, tokensRead, type UseTotal } from './modelUse';

const total: UseTotal = {
	calls: 1234, failed: 2, seconds: 51.4, cost_usd: 0.2581,
	input_tokens: 33908, cache_write_tokens: 32940, cache_read_tokens: 1442, output_tokens: 5840
};

describe('model use', () => {
	it('adds up every kind of token the model read', () => {
		expect(tokensRead(total)).toBe(68290);
	});
	it('writes counts, prices and durations for the table', () => {
		expect(count(68290)).toBe('68,290');
		expect(price(0.2581)).toBe('$0.26');
		expect(duration(51.4)).toBe('51 s');
		expect(duration(600)).toBe('10 min');
	});
	it('names failed calls only when there are some', () => {
		expect(callsText(total)).toBe('1,234 (2 failed)');
		expect(callsText({ ...total, failed: 0 })).toBe('1,234');
	});
});
