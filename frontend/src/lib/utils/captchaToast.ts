import type { CaptchaDetectedMsg } from '$lib/types/ws';

/** The notice for a CAPTCHA. It stays longer than others: the run waits for the owner. */
export function captchaToast(msg: CaptchaDetectedMsg) {
	return {
		message: `CAPTCHA on ${msg.site}. Solve it in the JobPilot Chrome.`,
		options: { kind: 'warning' as const, duration: 30_000 }
	};
}
