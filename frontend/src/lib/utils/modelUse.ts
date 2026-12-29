/** One total of recorded model calls, as `GET /api/usage` gives it. */
export interface UseTotal {
	name?: string;
	calls: number;
	failed: number;
	seconds: number;
	cost_usd: number;
	input_tokens: number;
	cache_write_tokens: number;
	cache_read_tokens: number;
	output_tokens: number;
}

export interface ModelUse {
	today: UseTotal;
	by_purpose: UseTotal[];
	by_model: UseTotal[];
	by_day: UseTotal[];
}

/** Everything the model read: new input and both kinds of cached input. */
export function tokensRead(total: UseTotal): number {
	return total.input_tokens + total.cache_write_tokens + total.cache_read_tokens;
}

export function count(value: number): string {
	return Math.round(value).toLocaleString('en-US');
}

export function price(value: number): string {
	return '$' + value.toFixed(2);
}

/** "12 s" below two minutes, else "3 min". */
export function duration(seconds: number): string {
	return seconds < 120 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
}

export function callsText(total: UseTotal): string {
	return count(total.calls) + (total.failed ? ` (${count(total.failed)} failed)` : '');
}
