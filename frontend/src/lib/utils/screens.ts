/** The five screens of the navigation, and where each address belongs. Every old address stays. */

export interface Screen {
	href: string;
	label: string;
	/** The pages of this screen, shown as tabs at its top. The first one is the screen's own address. */
	tabs?: { href: string; label: string }[];
	/** Addresses below this one that belong here too. */
	below?: string;
}

export const SCREENS: Screen[] = [
	{ href: '/', label: 'Today' },
	{ href: '/queue', label: 'Jobs', below: '/jobs/' },
	{
		href: '/tracker',
		label: 'Applications',
		tabs: [
			{ href: '/tracker', label: 'Tracker' },
			{ href: '/inbox', label: 'Inbox' },
			{ href: '/analytics', label: 'Statistics' }
		]
	},
	{
		href: '/cv',
		label: 'Documents',
		tabs: [
			{ href: '/cv', label: 'CV' },
			{ href: '/letters', label: 'Letters' }
		]
	},
	{ href: '/settings', label: 'Settings' }
];

/** The screen that holds *path*; undefined for a page outside the navigation, such as set-up. */
export function screenOf(path: string): Screen | undefined {
	return SCREENS.find(
		({ href, tabs, below }) =>
			href === path || tabs?.some((tab) => tab.href === path) || (below && path.startsWith(below))
	);
}

// ── Settings ─────────────────────────────────────────────────────────────────

/** The groups of Settings. A section keeps the name that `/settings?tab=` always had. */
export const SETTINGS = [
	{
		id: 'you',
		label: 'You',
		sections: [
			{ id: 'profile', label: 'Profile' },
			{ id: 'criteria', label: 'Criteria' },
			{ id: 'answers', label: 'Answers' }
		]
	},
	{
		id: 'search',
		label: 'Search',
		sections: [
			{ id: 'search', label: 'Preferences' },
			{ id: 'sites', label: 'Sites' },
			{ id: 'sources', label: 'Sources' },
			{ id: 'monitor', label: 'Monitor' }
		]
	},
	{
		id: 'automation',
		label: 'Automation',
		sections: [
			{ id: 'autopilot', label: 'Level' },
			{ id: 'form-model', label: 'Form model' },
			{ id: 'phone', label: 'Phone page' }
		]
	},
	{
		id: 'system',
		label: 'System',
		sections: [
			{ id: 'integrations', label: 'Integrations' },
			{ id: 'system', label: 'Status' }
		]
	}
] as const;

export type SettingsGroup = (typeof SETTINGS)[number];
export type SettingsSection = SettingsGroup['sections'][number]['id'];

/** The section that the address asks for, with its group. Gmail sends the owner back without a tab. */
export function settingsPlace(query: URLSearchParams): {
	group: SettingsGroup;
	section: SettingsSection;
} {
	const fromGmail = query.has('gmail_connected') || query.has('gmail_error');
	const asked = query.get('tab') ?? (fromGmail ? 'integrations' : null);
	for (const group of SETTINGS) {
		const section = group.sections.find(({ id }) => id === asked);
		if (section) return { group, section: section.id };
	}
	return { group: SETTINGS[0], section: 'profile' };
}
