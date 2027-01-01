/** The list of sent applications: which rows are in it and what each one says. */

import type { Application } from '$lib/types/api';
import { serverDate } from './dates';
import { columnFor, needsUserAction, stateOf } from './trackerColumns';

/** It reached an employer. Prepared, unverified, cancelled and failed rows did not, or may not have. */
export const isSent = (status: string): boolean =>
	!['to_submit', 'not_submitted'].includes(columnFor(status));

const newestFirst = (date: (app: Application) => string) => (a: Application, b: Application) =>
	serverDate(date(b)).getTime() - serverDate(date(a)).getTime();

export const sentRows = (applications: Application[]): Application[] =>
	applications
		.filter((app) => isSent(app.status))
		.sort(newestFirst((app) => app.applied_at ?? app.created_at));

/** Prepared or tried: only the owner can say whether these were sent. */
export const notConfirmed = (applications: Application[]): Application[] =>
	applications
		.filter((app) => needsUserAction(app.status))
		.sort(newestFirst((app) => app.created_at));

export function proofText(app: Application): string {
	if (app.confirmation_source === 'user') return 'Confirmed by you';
	if (app.confirmation_source !== 'destination') return 'None';
	const words = app.confirmation_evidence;
	return words ? `The site: ${words}` : 'The site confirmed it';
}

/** What the date of a row that is not recorded as sent stands for. */
export function unsentWord(status: string): string {
	if (status === 'awaiting_submission') return 'Prepared';
	if (status === 'needs_verification') return 'Tried';
	return ['failed', 'cancelled'].includes(status) ? 'Stopped' : 'Started';
}

export interface Reply {
	text: string;
	/** One or two words for a chip. */
	chip: string;
	/** A server time; null when the state was set without one. */
	date: string | null;
	/** False for a mail that could not be sorted: it is shown and not counted. */
	counted: boolean;
}

/** States of the application that mean the employer answered. */
const ANSWERED: Record<string, string> = {
	heard_back: 'Heard back',
	interview: 'Interview',
	offer: 'Offer',
	rejected: 'Rejected'
};

/** The sorted mails that answer, each with the words and the state it stands for. */
const MAIL: Record<string, [text: string, state: string, chip: string]> = {
	interview_invite: ['Mail looks like an interview invitation', 'interview', 'Maybe interview'],
	offer: ['Mail looks like an offer', 'offer', 'Maybe offer'],
	rejection: ['Mail looks like a rejection', 'rejected', 'Maybe rejected'],
	info_request: ['Mail asks for more information', 'heard_back', 'Question']
};

/**
 * The latest answer of the employer; null while there is none. An event without its state is
 * one the owner took back, so only the state and the linked mail count.
 */
export function replyOf(app: Application): Reply | null {
	const [text, means, chip] = MAIL[app.reply_category ?? ''] ?? ['A mail arrived', '', 'Mail'];
	const mail = app.reply_at ? { text, chip, date: app.reply_at, counted: means !== '' } : null;
	const status = stateOf(app);
	const state = ANSWERED[status];
	if (!state) return mail;
	const noted = app.events?.findLast((event) => event.event_type === status)?.event_date;
	// Mail never changes the state: a later one is the newer answer.
	if (noted && mail?.counted && serverDate(mail.date) > serverDate(noted)) return mail;
	// A state set without an event takes a date only from a mail that says the same.
	const date = noted ?? (means === status ? mail?.date : null) ?? null;
	return { text: state, chip: state, date, counted: true };
}

export interface SentCounts {
	today: number;
	week: number;
	all: number;
	replies: number;
}

/** "Today" is the day on the owner's clock; the week is the last seven times 24 hours. */
export function sentCounts(applications: Application[], now = new Date()): SentCounts {
	const rows = sentRows(applications);
	const dates = rows.flatMap((app) => (app.applied_at ? [serverDate(app.applied_at)] : []));
	const weekAgo = now.getTime() - 7 * 86_400_000;
	return {
		today: dates.filter((date) => date.toDateString() === now.toDateString()).length,
		week: dates.filter((date) => date.getTime() >= weekAgo).length,
		all: rows.length,
		replies: rows.filter((app) => replyOf(app)?.counted).length
	};
}

/** Only a web address becomes a link: the address of a posting comes from another site. */
export const webLink = (url: string | null | undefined): string | null =>
	url && /^https?:\/\//i.test(url) ? url : null;
