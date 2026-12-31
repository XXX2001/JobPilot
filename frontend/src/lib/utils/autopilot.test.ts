import { describe, expect, it } from 'vitest';
import type { AutopilotStatus } from '$lib/types/assist';
import { OPTIONS, disclosure, formOf, newlyAllowed, pickHint, shownLevel, stateText, withLevel } from './autopilot';

const status = (overrides: Partial<AutopilotStatus> = {}): AutopilotStatus => ({
	on: false, source: 'off', level: 'off', paused: false, accept_terms: false, auto_pick: false, send_written: false, site_profile: false,
	declare_notices: false, verify_forms: false,
	active_from: '08:30', active_until: '20:30', confirmed_at: null, daily_limit: 10,
	confirmation: { enabled: ['Sends.'], accept_terms: ['Accepts.'], auto_pick: ['Picks.'], send_written: ['Texts.'], site_profile: ['Profile.'],
		declare_notices: ['Declares.'], verify_forms: ['Verifies.'] },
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
	it('a level sets the switch and every option', () => {
		const off = status();
		const full = withLevel(formOf(off), 'full', off);
		expect(full.enabled && OPTIONS.every(([name]) => full[name])).toBe(true);
		expect(newlyAllowed(full, off)).toEqual(['enabled', ...OPTIONS.map(([name]) => name)]);
		expect(shownLevel(full, off)).toBe('full');
		const careful = withLevel(full, 'careful', off);
		expect(careful.enabled).toBe(true);
		expect(OPTIONS.some(([name]) => careful[name])).toBe(false);
		expect(shownLevel(careful, off)).toBe('careful');
		expect(shownLevel({ ...careful, declare_notices: true }, off)).toBe('custom');
		// Off drops unsaved choices: it asks for nothing.
		expect(withLevel(full, 'off', off)).toEqual(formOf(off));
	});
	it('asks again for stored options when autopilot is switched on again', () => {
		const off = status({ auto_pick: true, declare_notices: true });
		expect(newlyAllowed({ ...formOf(off), enabled: true }, off)).toEqual(['enabled', 'auto_pick', 'declare_notices']);
	});
	it('shows the level of the server until a switch is changed', () => {
		const run = status({ source: 'run', level: 'careful', on: true });
		expect(shownLevel(formOf(run), run)).toBe('careful');
		expect(shownLevel({ ...formOf(run), active_from: '09:00' }, run)).toBe('careful');
		expect(shownLevel({ ...formOf(run), auto_pick: true }, run)).toBe('custom');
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
	it('says when it picks jobs itself and has none to pick', () => {
		const picking = { source: 'settings' as const, on: true, auto_pick: true };
		expect(pickHint(status({ ...picking, apply_first: 0, maybe: 4 }))).toContain('0 jobs in Apply first, 4 in Maybe');
		expect(pickHint(status({ ...picking, apply_first: 0, maybe: 0 }))).toContain('nothing to pick');
		expect(pickHint(status({ ...picking, apply_first: 2, maybe: 4 }))).toBe('');
		// The owner picks, or autopilot is paused: nothing to say.
		expect(pickHint(status({ source: 'settings', on: true, apply_first: 0, maybe: 4 }))).toBe('');
		expect(pickHint(status({ ...picking, on: false, paused: true, maybe: 4 }))).toBe('');
	});
	it('says plainly whether JobPilot sends', () => {
		expect(stateText(status())).toContain('you send every form yourself');
		expect(stateText(status({ source: 'settings', on: true }))).toContain('at most 10 a day');
		expect(stateText(status({ source: 'run', paused: true }))).toContain('sends nothing by itself');
		expect(stateText(status({ source: 'settings', on: true, opens_at: '2026-12-29T07:38:24' }), (utc) => utc.slice(11, 16)))
			.toBe('Autopilot is on, outside its active hours: it starts the next form at 07:38.');
	});
});
