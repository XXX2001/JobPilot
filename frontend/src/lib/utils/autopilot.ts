import type { AutopilotInput, AutopilotLevel, AutopilotOption, AutopilotStatus } from '$lib/types/assist';

export const OPTIONS: [AutopilotOption, string][] = [
	['accept_terms', 'Accept required privacy notices and terms'],
	['auto_pick', 'Pick jobs from "Apply first" by itself'],
	['send_written', 'Send texts the form model wrote'],
	['site_profile', 'Send on LinkedIn, Indeed and Welcome to the Jungle, with my profile there'],
	['declare_notices', 'Tick required "I have read and accept" boxes'],
	['verify_forms', 'Verify each form before sending and hold anything that is not a normal application']
];

export const LEVELS: [Exclude<AutopilotLevel, 'custom'>, string, string][] = [
	['off', 'Off', 'You send every form yourself.'],
	['careful', 'Careful', 'Sends by itself. Holds any form that needs consent or terms, a written text, your profile on the site, or an answer you have not stored.'],
	['full', 'Full', 'Turns on every option: picks jobs, accepts required terms, ticks required "I have read and accept" boxes, sends written texts and your site profile, and verifies each form before sending.']
];

export type AutopilotForm = Omit<AutopilotInput, 'confirm'>;

export const formOf = (status: AutopilotStatus): AutopilotForm => ({
	// Started for one run: the stored switch is still off.
	enabled: status.source === 'settings',
	accept_terms: status.accept_terms,
	auto_pick: status.auto_pick,
	send_written: status.send_written,
	site_profile: status.site_profile,
	declare_notices: status.declare_notices,
	verify_forms: status.verify_forms,
	active_from: status.active_from,
	active_until: status.active_until
});

/** What this form allows that is not allowed yet: each needs the owner's yes. */
export function newlyAllowed(form: AutopilotForm, status: AutopilotStatus): ('enabled' | AutopilotOption)[] {
	const saved = formOf(status);
	// Switching autopilot on brings the stored options back into force: they are read again.
	const starts = form.enabled && !saved.enabled;
	return SWITCHES.filter((name) => form[name] && (starts || !saved[name]));
}

const SWITCHES = ['enabled' as const, ...OPTIONS.map(([name]) => name)];

/** The form with a level chosen. Off keeps the stored options, so it allows nothing new. */
export function withLevel(
	form: AutopilotForm, level: Exclude<AutopilotLevel, 'custom'>, status: AutopilotStatus
): AutopilotForm {
	const saved = formOf(status);
	const next = { ...form, enabled: level !== 'off' };
	for (const [name] of OPTIONS) next[name] = level === 'off' ? saved[name] : level === 'full';
	return next;
}

/** The server's level while the switches are as stored, else the level the form would make. */
export function shownLevel(form: AutopilotForm, status: AutopilotStatus): AutopilotLevel {
	const saved = formOf(status);
	if (SWITCHES.every((name) => form[name] === saved[name])) return status.level;
	// A run started with autopilot goes on while the stored switch is off.
	if (!form.enabled && status.source !== 'run') return 'off';
	if (OPTIONS.every(([name]) => form[name])) return 'full';
	return OPTIONS.some(([name]) => form[name]) ? 'custom' : 'careful';
}

/** The sentences the owner confirms. Without all of them nothing can be confirmed. */
export function disclosure(names: ('enabled' | AutopilotOption)[], status: AutopilotStatus): string[] | null {
	const texts = names.map((name) => status.confirmation[name] ?? []);
	return texts.some((lines) => !lines.length) ? null : texts.flat();
}

/**
 * Autopilot picks jobs itself and has none left to pick. It takes them from "Apply first" only,
 * so the jobs in "Maybe" wait for the owner.
 */
export function pickHint(status: AutopilotStatus): string {
	if (!status.on || !status.auto_pick || (status.apply_first ?? 0) > 0) return '';
	const maybe = status.maybe ?? 0;
	return maybe
		? `0 jobs in Apply first, ${maybe} in Maybe: autopilot picks only from Apply first, so prepare the Maybe jobs you want yourself.`
		: '0 jobs in Apply first: autopilot has nothing to pick until the next search.';
}

/** The local clock time of a moment the server gives in UTC without a zone. */
export function localClock(utc: string): string {
	const moment = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(utc) ? utc : utc + 'Z');
	return moment.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
}

/** One line about what autopilot does now. */
export function stateText(status: AutopilotStatus, clock: (utc: string) => string = localClock): string {
	if (status.source === 'off') return 'Autopilot is off: you send every form yourself.';
	const run = status.source === 'run' ? ' for this run' : '';
	if (status.paused) return `Autopilot is paused${run}: JobPilot sends nothing by itself.`;
	// The start of a day is drawn up to 45 minutes after "active from", so the hour alone does not say it.
	if (status.opens_at) return `Autopilot is on${run}, outside its active hours: it starts the next form at ${clock(status.opens_at)}.`;
	return `Autopilot is on${run}: JobPilot sends ready forms by itself, at most ${status.daily_limit} a day.`;
}

