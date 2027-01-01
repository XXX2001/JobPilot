import type { PrepareRequest } from '$lib/types/assist';
import type { BlockedAction } from '$lib/types/today';
import { groupRequests } from '$lib/utils/prepare';
import { needsUserAction } from '$lib/utils/trackerColumns';

export interface Waiting {
	count: number;
	/** Why it waits, in words that follow the count. */
	text: string;
	href: string;
}

const say = (count: number, one: string, more: string, href: string): Waiting[] =>
	count ? [{ count, text: count === 1 ? one : more, href }] : [];

/** What waits for the owner and why: the open forms, then what only the tracker and Settings know. */
export function waitingForOwner(requests: PrepareRequest[], actions: BlockedAction[]): Waiting[] {
	const { ready, questions, signin, failed } = groupRequests(requests);
	// A form that stopped may still have been sent: only the owner can tell.
	const unclear = failed.filter((row) => needsUserAction(row.application_status ?? ''));
	const asks = questions.filter((row) => row.questions.length).length;
	const captcha = signin.filter((row) => row.waiting_for === 'captcha').length;
	const forms = [
		...say(ready.length, 'form is filled: check it and send it', 'forms are filled: check them and send them', '/queue'),
		...say(asks, 'form needs an answer from you', 'forms need an answer from you', '/queue'),
		...say(questions.length - asks, 'form needs a step from you', 'forms need a step from you', '/queue'),
		...say(captcha, 'form waits for a CAPTCHA', 'forms wait for a CAPTCHA', '/queue'),
		...say(signin.length - captcha, 'form waits for you to sign in', 'forms wait for you to sign in', '/queue'),
		...say(unclear.length, 'form stopped: say if it was sent', 'forms stopped: say if they were sent', '/queue')
	];
	// The same application is counted once: a form above has its row in the tracker too.
	const shown = new Set(
		[...ready, ...questions, ...signin, ...unclear]
			.filter((row) => needsUserAction(row.application_status ?? ''))
			.map((row) => row.application_id)
	);
	const rest = actions.flatMap((action): Waiting[] => {
		if (action.kind === 'pending_application') {
			return say(Math.max(0, action.count - shown.size), 'application: say if you sent it', 'applications: say if you sent them', action.href);
		}
		if (action.kind === 'broken_session') {
			return say(action.count, 'site login has expired', 'site logins have expired', '/settings?tab=sites');
		}
		return [{ count: action.count, text: action.label.replace(/^\d+ /, ''), href: action.href }];
	});
	return [...forms, ...rest];
}
