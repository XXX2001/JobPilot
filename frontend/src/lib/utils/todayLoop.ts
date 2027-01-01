import type { Application, QueueMatch } from '$lib/types/api';
import type { PrepareRequest } from '$lib/types/assist';
import type { BlockedAction } from '$lib/types/today';
import { serverDate } from '$lib/utils/dates';
import { groupRequests } from '$lib/utils/prepare';
import { columnFor, needsUserAction } from '$lib/utils/trackerColumns';

export interface Waiting {
	count: number;
	/** Why it waits, in words that follow the count. */
	text: string;
	href: string;
	/** One or more applications; else something about JobPilot itself, as an expired login. */
	application: boolean;
}

/** Jobs that joined the list since midnight here. An older posting can join after a new scoring. */
export const newToday = (matches: QueueMatch[], now = new Date()): number =>
	matches.filter((match) => serverDate(match.matched_at).toDateString() === now.toDateString()).length;

/**
 * Applications that reached an employer in the day of the limit, which ends at *resetsAt*. One that
 * the owner logged by hand is not JobPilot's. The limit's own counter says something else: it
 * counts a form that is being filled, and not one that the owner sent from its tab.
 */
export const sentToday = (applications: Application[], resetsAt: string): number =>
	sentRows(applications, resetsAt).length;

/** When the day of the limit began, which ends at *resetsAt*. */
export const dayStart = (resetsAt: string): number => serverDate(resetsAt).getTime() - 24 * 3600 * 1000;

/** The applications that {@link sentToday} counts. */
export function sentRows(applications: Application[], resetsAt: string): Application[] {
	const start = dayStart(resetsAt);
	return applications.filter(
		(row) =>
			row.method !== 'manual' &&
			!['to_submit', 'not_submitted'].includes(columnFor(row.status)) &&
			row.applied_at &&
			serverDate(row.applied_at).getTime() >= start
	);
}

const say = (count: number, one: string, more: string, href: string, application = true): Waiting[] =>
	count ? [{ count, text: count === 1 ? one : more, href, application }] : [];

/** The applications that are not confirmed and why: the forms, then what only the tracker and Settings know. */
export function waitingForOwner(requests: PrepareRequest[], actions: BlockedAction[]): Waiting[] {
	const { ready, questions, signin, failed, ended } = groupRequests(requests);
	// A form that stopped may still have been sent.
	const unclear = failed.filter((row) => needsUserAction(row.application_status ?? ''));
	const picked = ended.filter((row) => needsUserAction(row.application_status ?? ''));
	const asks = questions.filter((row) => row.questions.length).length;
	const captcha = signin.filter((row) => row.waiting_for === 'captcha').length;
	const forms = [
		...say(ready.length, 'form is filled: check it and send it', 'forms are filled: check them and send them', '/queue'),
		...say(asks, 'form needs an answer from you', 'forms need an answer from you', '/queue'),
		...say(questions.length - asks, 'form needs a step from you', 'forms need a step from you', '/queue'),
		...say(captcha, 'form waits for a CAPTCHA', 'forms wait for a CAPTCHA', '/queue'),
		...say(signin.length - captcha, 'form waits for you to sign in', 'forms wait for you to sign in', '/queue'),
		...say(unclear.length + picked.length, 'form stopped and may have been sent', 'forms stopped and may have been sent', '/queue')
	];
	// The same application is counted once. The server's count leaves out `pending` rows and picked forms.
	const shown = new Set(
		[...ready, ...questions, ...signin, ...unclear]
			.filter((row) => ['awaiting_submission', 'needs_verification'].includes(row.application_status ?? ''))
			.map((row) => row.application_id)
	);
	const rest = actions.flatMap((action): Waiting[] => {
		if (action.kind === 'pending_application') {
			return say(Math.max(0, action.count - shown.size), 'application is not confirmed as sent', 'applications are not confirmed as sent', action.href);
		}
		if (action.kind === 'broken_session') {
			return say(action.count, 'site login has expired', 'site logins have expired', '/settings?tab=sites', false);
		}
		return [{ count: action.count, text: action.label.replace(/^\d+ /, ''), href: action.href, application: false }];
	});
	return [...forms, ...rest];
}
