import type { AutopilotInput, AutopilotOption, AutopilotStatus } from '$lib/types/assist';

export const OPTIONS: [AutopilotOption, string][] = [
	['accept_terms', 'Accept required privacy notices and terms'],
	['auto_pick', 'Pick jobs from "Apply first" by itself'],
	['send_written', 'Send texts the form model wrote']
];

export type AutopilotForm = Omit<AutopilotInput, 'confirm'>;

export const formOf = (status: AutopilotStatus): AutopilotForm => ({
	// Started for one run: the stored switch is still off.
	enabled: status.source === 'settings',
	accept_terms: status.accept_terms,
	auto_pick: status.auto_pick,
	send_written: status.send_written,
	active_from: status.active_from,
	active_until: status.active_until
});

/** What this form allows that is not allowed yet: each needs the owner's yes. */
export function newlyAllowed(form: AutopilotForm, status: AutopilotStatus): ('enabled' | AutopilotOption)[] {
	const saved = formOf(status);
	return (['enabled', 'accept_terms', 'auto_pick', 'send_written'] as const).filter(
		(name) => form[name] && !saved[name]
	);
}

/** The sentences the owner confirms. Without all of them nothing can be confirmed. */
export function disclosure(names: ('enabled' | AutopilotOption)[], status: AutopilotStatus): string[] | null {
	const texts = names.map((name) => status.confirmation[name] ?? []);
	return texts.some((lines) => !lines.length) ? null : texts.flat();
}

/** One line about what autopilot does now. */
export function stateText(status: AutopilotStatus): string {
	if (status.source === 'off') return 'Autopilot is off: you send every form yourself.';
	const run = status.source === 'run' ? ' for this run' : '';
	if (status.paused) return `Autopilot is paused${run}: JobPilot sends nothing by itself.`;
	return `Autopilot is on${run}: JobPilot sends ready forms by itself, at most ${status.daily_limit} a day.`;
}

