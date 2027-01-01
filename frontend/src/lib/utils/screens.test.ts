import { describe, expect, it } from 'vitest';
import { SCREENS, SETTINGS, screenOf, settingsPlace } from './screens';

const place = (query: string) => {
	const { group, section } = settingsPlace(new URLSearchParams(query));
	return `${group.id}/${section}`;
};

describe('screens', () => {
	it('has five screens and a place for every old address', () => {
		expect(SCREENS.map(({ label }) => label)).toEqual([
			'Today', 'Jobs', 'Applications', 'Documents', 'Settings'
		]);
		const old = {
			'/': 'Today', '/queue': 'Jobs', '/jobs/12': 'Jobs', '/tracker': 'Applications',
			'/inbox': 'Applications', '/analytics': 'Applications', '/cv': 'Documents',
			'/letters': 'Documents', '/settings': 'Settings'
		};
		for (const [path, label] of Object.entries(old)) expect(screenOf(path)?.label).toBe(label);
		expect(screenOf('/onboarding')).toBeUndefined();
	});

	it('opens the group and the section of every old ?tab= value', () => {
		const old = {
			profile: 'you', answers: 'you', criteria: 'you',
			search: 'search', sites: 'search', sources: 'search', monitor: 'search',
			autopilot: 'automation', 'form-model': 'automation',
			integrations: 'system', system: 'system'
		};
		for (const [tab, group] of Object.entries(old)) expect(place(`tab=${tab}`)).toBe(`${group}/${tab}`);
		expect(SETTINGS).toHaveLength(4);
	});

	it('falls back to the profile, and shows Gmail after its sign-in', () => {
		expect(place('')).toBe('you/profile');
		expect(place('tab=gone')).toBe('you/profile');
		expect(place('gmail_connected=1')).toBe('system/integrations');
		expect(place('gmail_error=access_denied')).toBe('system/integrations');
	});
});
