import type { AutopilotInput, AutopilotOption, AutopilotStage, AutopilotStatus } from '$lib/types/assist';

export const OPTIONS: [AutopilotOption, string][] = [
	['accept_terms', 'Accept required privacy notices and terms'],
	['auto_pick', 'Pick jobs from "Apply first" by itself'],
	['send_written', 'Send texts the form model wrote'],
	['site_profile', 'Send on LinkedIn, Indeed and Welcome to the Jungle, with my profile there'],
	['declare_notices', 'Tick required "I have read and accept" boxes'],
	['verify_forms', 'Verify each form before sending and hold anything that is not a normal application']
];

export const LEVELS: [AutopilotStage, string, string][] = [
	['off', 'Off', 'Nothing starts by itself.'],
	['find', 'Find', 'Searches the job sites every day. You choose what to do with the jobs.'],
	['prepare', 'Prepare', 'Also picks the best jobs and fills their forms. You check each one and press Send.'],
	['send', 'Send', 'Also accepts required terms, creates site accounts and sends the applications, up to your daily limit.']
];

export type AutopilotForm = Omit<AutopilotInput, 'confirm'>;

export const formOf = (status: AutopilotStatus): AutopilotForm => ({
	// Started for one run: the stored switch is still off.
	enabled: status.stage === 'send' && status.source === 'settings',
	stage: status.stage === 'send' ? 'find' : status.stage,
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
export function newlyAllowed(form: AutopilotForm, status: AutopilotStatus): ('enabled' | 'prepare' | AutopilotOption)[] {
	const saved = formOf(status);
	// Switching autopilot on brings the stored options back into force: they are read again.
	const starts = form.enabled && !saved.enabled;
	const result: ('enabled' | 'prepare' | AutopilotOption)[] = [];
	if (!form.enabled && form.stage === 'prepare' && (status.stage === 'off' || status.stage === 'find')) result.push('prepare');
	if (form.enabled && !saved.enabled) result.push('enabled');
	for (const [name] of OPTIONS) {
		if (!form[name]) continue;
		// Stored options are re-read only while sending is on; a newly switched-on
		// option needs the owner's yes even below the Send level.
		if (form.enabled ? (starts || !saved[name]) : !saved[name]) result.push(name);
	}
	return result;
}

const SWITCHES = ['enabled' as const, 'stage' as const, ...OPTIONS.map(([name]) => name)];

/** The form with a level chosen. Options start from the saved ones; with none saved, Send takes all. */
export function withLevel(form: AutopilotForm, level: AutopilotStage, status: AutopilotStatus): AutopilotForm {
	const saved = formOf(status);
	const next: AutopilotForm = { ...form, enabled: level === 'send', stage: level === 'send' ? saved.stage : level };
	const all = level === 'send' && status.stage !== 'send' && !OPTIONS.some(([name]) => saved[name]);
	for (const [name] of OPTIONS) next[name] = all || saved[name];
	return next;
}

/** The server's stage while the switches are as stored, else the stage the form would make. */
export function shownLevel(form: AutopilotForm, status: AutopilotStatus): AutopilotStage {
	if (form.enabled) return 'send';
	// A run started with autopilot goes on while the stored switch is off.
	const saved = formOf(status);
	if (status.source === 'run' && SWITCHES.every((name) => form[name] === saved[name])) return status.stage;
	return form.stage;
}

/** The sentences the owner confirms. Without all of them nothing can be confirmed. */
export function disclosure(names: ('enabled' | 'prepare' | AutopilotOption)[], status: AutopilotStatus): string[] | null {
	const texts = names.map((name) => status.confirmation[name] ?? []);
	return texts.some((lines) => !lines.length) ? null : texts.flat();
}

/**
 * Autopilot picks jobs itself and has none left to pick. It takes them from "Apply first" only,
 * so the jobs in "Maybe" wait for the owner.
 */
export function pickHint(status: AutopilotStatus): string {
	if (status.paused || (status.apply_first ?? 0) > 0) return '';
	if (status.stage !== 'prepare' && (!status.on || !status.auto_pick)) return '';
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

/** One line about what automation does now. */
export function stateText(status: AutopilotStatus, clock: (utc: string) => string = localClock): string {
	if (status.stage === 'off') return status.chosen
		? 'Automation is off: nothing starts by itself.'
		: 'No level is chosen yet: JobPilot searches the job sites only when you ask.';
	if (status.stage === 'find') return 'JobPilot searches every day. You prepare and send.';
	const run = status.source === 'run' ? ' for this run' : '';
	if (status.stage === 'prepare') {
		if (status.paused) return `JobPilot is paused${run}: it fills no forms by itself.`;
		// The start of a day is drawn up to 45 minutes after "active from", so the hour alone does not say it.
		if (status.opens_at) return `JobPilot is on${run}, outside its active hours: it starts the next form at ${clock(status.opens_at)}.`;
		return 'JobPilot fills forms by itself and never sends: you press Send.';
	}
	if (status.paused) return `Autopilot is paused${run}: JobPilot sends nothing by itself.`;
	// The start of a day is drawn up to 45 minutes after "active from", so the hour alone does not say it.
	if (status.opens_at) return `Autopilot is on${run}, outside its active hours: it starts the next form at ${clock(status.opens_at)}.`;
	return `Autopilot is on${run}: JobPilot sends ready forms by itself, at most ${status.daily_limit} a day.`;
}

