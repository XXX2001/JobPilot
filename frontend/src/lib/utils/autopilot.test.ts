import { describe, expect, it } from 'vitest';
import type { AutopilotStatus } from '$lib/types/assist';
import { OPTIONS, disclosure, formOf, newlyAllowed, pickHint, picksItself, shownLevel, stateText, withLevel } from './autopilot';

const status = (overrides: Partial<AutopilotStatus> = {}): AutopilotStatus => ({
	on: false, source: 'off', stage: 'off', chosen: true, level: 'off', paused: false, accept_terms: false, auto_pick: false, send_written: false, site_profile: false,
	declare_notices: false, verify_forms: false,
	active_from: '08:30', active_until: '20:30', confirmed_at: null, daily_limit: 10,
	confirmation: { enabled: ['Sends.'], prepare: ['Prepares.'], accept_terms: ['Accepts.'], auto_pick: ['Picks.'], send_written: ['Texts.'], site_profile: ['Profile.'],
		declare_notices: ['Declares.'], verify_forms: ['Verifies.'] },
	...overrides
});
const sendStatus = (overrides: Partial<AutopilotStatus> = {}): AutopilotStatus =>
	status({ source: 'settings', stage: 'send', on: true, ...overrides });

describe('autopilot', () => {
	it('asks for each thing that is newly allowed, and for nothing else', () => {
		const off = status();
		expect(newlyAllowed(formOf(off), off)).toEqual([]);
		expect(newlyAllowed({ ...formOf(off), enabled: true, auto_pick: true }, off)).toEqual(['enabled', 'auto_pick']);
		const on = sendStatus({ auto_pick: true });
		expect(newlyAllowed({ ...formOf(on), auto_pick: false }, on)).toEqual([]);
		expect(newlyAllowed({ ...formOf(on), site_profile: true }, on)).toEqual(['site_profile']);
	});
	it('a level sets the switch and every option for Send', () => {
		const off = status();
		const send = withLevel(formOf(off), 'send', off);
		expect(send.enabled).toBe(true);
		expect(send.stage).toBe('off');
		expect(OPTIONS.every(([name]) => send[name])).toBe(true);
		expect(newlyAllowed(send, off)).toEqual(['enabled', ...OPTIONS.map(([name]) => name)]);
		expect(shownLevel(send, off)).toBe('send');
		const prepare = withLevel(send, 'prepare', off);
		expect(prepare.enabled).toBe(false);
		expect(prepare.stage).toBe('prepare');
		expect(OPTIONS.some(([name]) => prepare[name])).toBe(false);
		expect(shownLevel(prepare, off)).toBe('prepare');
		const find = withLevel(prepare, 'find', off);
		expect(find.enabled).toBe(false);
		expect(find.stage).toBe('find');
		expect(shownLevel(find, off)).toBe('find');
		// Off drops unsaved choices: it asks for nothing.
		expect(withLevel(send, 'off', off)).toEqual(formOf(off));
	});
	it('going to prepare asks for prepare only', () => {
		const off = status();
		expect(newlyAllowed(withLevel(formOf(off), 'prepare', off), off)).toEqual(['prepare']);
		const find = status({ source: 'settings', stage: 'find' });
		expect(newlyAllowed(withLevel(formOf(find), 'prepare', find), find)).toEqual(['prepare']);
	});
	it('going from send down to prepare asks for nothing', () => {
		const on = sendStatus({ accept_terms: true, auto_pick: true, send_written: true, site_profile: true, declare_notices: true, verify_forms: true });
		expect(newlyAllowed(withLevel(formOf(on), 'prepare', on), on)).toEqual([]);
	});
	it('going to send from find asks for enabled and every option', () => {
		const find = status({ source: 'settings', stage: 'find' });
		const send = withLevel(formOf(find), 'send', find);
		expect(send.enabled).toBe(true);
		expect(newlyAllowed(send, find)).toEqual(['enabled', ...OPTIONS.map(([name]) => name)]);
	});
	it('coming back to send keeps an own mix of options, and asks for it again', () => {
		const prepare = status({ stage: 'prepare', auto_pick: true });
		const send = withLevel(formOf(prepare), 'send', prepare);
		expect(send.accept_terms).toBe(false);
		expect(newlyAllowed(send, prepare)).toEqual(['enabled', 'auto_pick']);
	});
	it('choosing send again when saved as send keeps the saved options', () => {
		const on = sendStatus({ auto_pick: true });
		const again = withLevel(formOf(on), 'send', on);
		expect(again.enabled).toBe(true);
		expect(again).toEqual(formOf(on));
		expect(newlyAllowed(again, on)).toEqual([]);
	});
	it('asks again for stored options when autopilot is switched on again', () => {
		const off = status({ auto_pick: true, declare_notices: true });
		expect(newlyAllowed({ ...formOf(off), enabled: true }, off)).toEqual(['enabled', 'auto_pick', 'declare_notices']);
	});
	it('shows the stage of the server until a switch is changed', () => {
		const run = status({ source: 'run', stage: 'send', on: true });
		expect(formOf(run).enabled).toBe(false);
		expect(formOf(run).stage).toBe('find');
		expect(shownLevel(formOf(run), run)).toBe('send');
		expect(shownLevel({ ...formOf(run), active_from: '09:00' }, run)).toBe('send');
		expect(shownLevel({ ...formOf(run), auto_pick: true }, run)).toBe('find');
		expect(shownLevel({ ...formOf(run), stage: 'prepare' }, run)).toBe('prepare');
		const saved = status({ source: 'settings', stage: 'prepare' });
		expect(shownLevel(formOf(saved), saved)).toBe('prepare');
		expect(shownLevel({ ...formOf(saved), enabled: true }, saved)).toBe('send');
	});
	it('a run started with autopilot is not a stored confirmation', () => {
		const run = status({ source: 'run', stage: 'send', on: true });
		expect(formOf(run).enabled).toBe(false);
		expect(newlyAllowed({ ...formOf(run), enabled: true }, run)).toEqual(['enabled']);
	});
	it('nothing can be confirmed when a part of the text is missing', () => {
		expect(disclosure(['enabled', 'auto_pick'], status())).toEqual(['Sends.', 'Picks.']);
		expect(disclosure(['prepare'], status())).toEqual(['Prepares.']);
		const cut = status({ confirmation: { ...status().confirmation, auto_pick: [] } });
		expect(disclosure(['enabled', 'auto_pick'], cut)).toBeNull();
	});
	it('says when it picks jobs itself and has none to pick', () => {
		const picking = { source: 'settings' as const, stage: 'send' as const, on: true, auto_pick: true };
		expect(pickHint(status({ ...picking, apply_first: 0, maybe: 4 }))).toBe('');
		expect(pickHint(status({ ...picking, apply_first: 0, maybe: 0 }))).toContain('nothing to pick');
		expect(pickHint(status({ ...picking, apply_first: 2, maybe: 4 }))).toBe('');
		// The owner picks, or autopilot is paused: nothing to say.
		expect(pickHint(status({ source: 'settings', stage: 'send', on: true, apply_first: 0, maybe: 0 }))).toBe('');
		expect(pickHint(status({ ...picking, on: false, paused: true, maybe: 0 }))).toBe('');
		// At Prepare, picking does not depend on auto_pick or on sending.
		expect(pickHint(status({ stage: 'prepare', apply_first: 0, maybe: 0 }))).toContain('nothing to pick');
		expect(pickHint(status({ stage: 'prepare', paused: true, apply_first: 0, maybe: 0 }))).toBe('');
	});
	it('knows whether the next job comes without the owner', () => {
		expect(picksItself(sendStatus({ auto_pick: true, maybe: 3 }))).toBe(true);
		expect(picksItself(status({ stage: 'prepare', maybe: 3 }))).toBe(true);
		expect(picksItself(sendStatus({ auto_pick: true, maybe: 0, apply_first: 0 }))).toBe(false);
		expect(picksItself(sendStatus({ auto_pick: true, maybe: 3, paused: true }))).toBe(false);
		expect(picksItself(sendStatus({ maybe: 3 }))).toBe(false);
		expect(picksItself(status({ stage: 'find', maybe: 3 }))).toBe(false);
	});
	it('says plainly whether JobPilot sends', () => {
		expect(stateText(status())).toBe('Automation is off: nothing starts by itself.');
		expect(stateText(status({ source: 'settings', stage: 'find' }))).toBe('JobPilot searches every day. You prepare and send.');
		expect(stateText(status({ stage: 'prepare' }))).toBe('JobPilot fills forms by itself and never sends: you press Send.');
		expect(stateText(status({ stage: 'prepare', paused: true }))).toBe('JobPilot is paused: it fills no forms by itself.');
		expect(stateText(status({ stage: 'prepare', opens_at: '2026-12-29T07:38:24' }), (utc) => utc.slice(11, 16)))
			.toBe('JobPilot is on, outside its active hours: it starts the next form at 07:38.');
		expect(stateText(sendStatus())).toContain('at most 10 a day');
		expect(stateText(status({ source: 'run', stage: 'send', paused: true }))).toBe('Autopilot is paused for this run: JobPilot sends nothing by itself.');
		expect(stateText(sendStatus({ opens_at: '2026-12-29T07:38:24' }), (utc) => utc.slice(11, 16)))
			.toBe('Autopilot is on, outside its active hours: it starts the next form at 07:38.');
	});
});
