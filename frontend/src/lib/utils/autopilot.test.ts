import { describe, expect, it } from 'vitest';
import type { AutopilotStatus } from '$lib/types/assist';
import { disclosure, formOf, newlyAllowed, stateText } from './autopilot';

const status = (overrides: Partial<AutopilotStatus> = {}): AutopilotStatus => ({
	on: false, source: 'off', paused: false, accept_terms: false, auto_pick: false, send_written: false, site_profile: false,
	active_from: '08:30', active_until: '20:30', confirmed_at: null, daily_limit: 10,
	confirmation: { enabled: ['Sends.'], accept_terms: ['Accepts.'], auto_pick: ['Picks.'], send_written: ['Texts.'], site_profile: ['Profile.'] },
	...overrides
});

describe('autopilot', () => {
	it('asks for each thing that is newly allowed, and for nothing else', () => {
		const off = status();
		expect(newlyAllowed(formOf(off), off)).toEqual([]);
		expect(newlyAllowed({ ...formOf(off), enabled: true, auto_pick: true }, off)).toEqual(['enabled', 'auto_pick']);
		const on = status({ source: 'settings', auto_pick: true });
		expect(newlyAllowed({ ...formOf(on), auto_pick: false }, on)).toEqual([]);
		expect(newlyAllowed({ ...formOf(on), site_profile: true }, on)).toEqual(['site_profile']);
	});
	it('a run started with autopilot is not a stored confirmation', () => {
		const run = status({ source: 'run', on: true });
		expect(formOf(run).enabled).toBe(false);
		expect(newlyAllowed({ ...formOf(run), enabled: true }, run)).toEqual(['enabled']);
	});
	it('nothing can be confirmed when a part of the text is missing', () => {
		expect(disclosure(['enabled', 'auto_pick'], status())).toEqual(['Sends.', 'Picks.']);
		const cut = status({ confirmation: { ...status().confirmation, auto_pick: [] } });
		expect(disclosure(['enabled', 'auto_pick'], cut)).toBeNull();
	});
	it('says plainly whether JobPilot sends', () => {
		expect(stateText(status())).toContain('you send every form yourself');
		expect(stateText(status({ source: 'settings', on: true }))).toContain('at most 10 a day');
		expect(stateText(status({ source: 'run', paused: true }))).toContain('sends nothing by itself');
	});
});
