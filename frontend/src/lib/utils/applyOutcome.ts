import { ApiError } from '$lib/api';

/**
 * Review I10: what an apply response actually means for the user. HTTP 200
 * carries the domain outcome; only `confirmed` is an application the site
 * accepted, and `awaiting_user_submission` still needs the user to submit.
 */
export interface ApplyResultLike {
	status: string;
	method: string;
	message?: string;
	next_action_url?: string;
}

export interface ApplyOutcome {
	ok: boolean;
	text: string;
	/** The outcome in one or two words. */
	chip: 'Sent' | 'Prepared' | 'Not confirmed' | 'Not sent';
	url?: string;
}

/** A call without a result: refused before anything started, or cut off while the server may have gone on. */
export const failedApplyChip = (error: unknown): 'Not started' | 'Not confirmed' =>
	error instanceof ApiError && error.status < 500 ? 'Not started' : 'Not confirmed';

export function describeApplyResult(res: ApplyResultLike): ApplyOutcome {
	const why = res.message ? ` ${res.message}` : '';
	switch (res.status) {
		case 'confirmed':
			return { ok: true, chip: 'Sent', text: `Submitted and confirmed by the site.${why}` };
		case 'awaiting_user_submission':
			return {
				ok: true,
				chip: 'Prepared',
				text: `Prepared — now submit it on the job site, then mark it submitted in the tracker.${why}`,
				url: res.next_action_url || undefined
			};
		case 'needs_verification':
			return { ok: false, chip: 'Not confirmed', text: `Submission could not be verified — check the job site before retrying.${why}` };
		case 'cancelled':
			return { ok: false, chip: 'Not sent', text: `Cancelled.${why}` };
		default:
			return { ok: false, chip: 'Not sent', text: `Not submitted.${why}` };
	}
}
