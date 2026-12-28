import { describe, expect, it } from 'vitest';
import { captchaToast } from './captchaToast';

describe('captchaToast', () => {
	it('names the site and stays longer', () => {
		const toast = captchaToast({
			type: 'captcha_detected',
			site: 'example.com',
			job_id: 3,
			message: 'text of the server, not shown'
		});
		expect(toast.message).toBe('CAPTCHA on example.com. Solve it in the JobPilot Chrome.');
		expect(toast.options).toEqual({ kind: 'warning', duration: 30_000 });
	});
});
