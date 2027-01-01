<script lang="ts">
	import { Notice, PageHead, Tabs } from '$lib/components/ui';
	import ProfileTab from '$lib/components/settings/ProfileTab.svelte';
	import SearchTab from '$lib/components/settings/SearchTab.svelte';
	import CriteriaTab from '$lib/components/settings/CriteriaTab.svelte';
	import FormModelTab from '$lib/components/settings/FormModelTab.svelte';
	import AutopilotTab from '$lib/components/settings/AutopilotTab.svelte';
	import PhonePage from '$lib/components/settings/PhonePage.svelte';
	import AnswersTab from '$lib/components/settings/AnswersTab.svelte';
	import SessionSites from '$lib/components/settings/SessionSites.svelte';
	import SitesTab from '$lib/components/settings/SitesTab.svelte';
	import SourcesTab from '$lib/components/settings/SourcesTab.svelte';
	import MonitorTab from '$lib/components/settings/MonitorTab.svelte';
	import IntegrationsTab from '$lib/components/settings/IntegrationsTab.svelte';
	import SystemTab from '$lib/components/settings/SystemTab.svelte';
	import { page } from '$app/state';
	import { SETTINGS, settingsPlace, type SettingsGroup, type SettingsSection } from '$lib/utils/screens';
	import { keepInView } from '$lib/utils/keepInView';

	/** A link such as /settings?tab=form-model opens its group and brings that section into view. */
	const place = $derived(settingsPlace(page.url.searchParams));
	const open = $derived(place.group.id);
	let content = $state<HTMLElement | null>(null);
	let error = $state('');
	let successMsg = $state('');
	// Bumped to ask the (always-mounted) Sites section to reload after a credential
	// session is cleared, mirroring the original page's clearSession -> loadSites().
	let sitesRefreshKey = $state(0);

	let stop = () => {};
	/** The first section is the top of the page: there the header stays in view too. */
	function show(group: SettingsGroup, section: SettingsSection) {
		stop();
		const target = section === group.sections[0].id ? 'settings-top' : `section-${section}`;
		stop = content ? keepInView(target, content) : () => {};
	}
	$effect(() => {
		show(place.group, place.section);
		return () => stop();
	});
	const groups = SETTINGS.map((group) => ({
		id: group.id,
		label: group.label,
		href: `/settings?tab=${group.sections[0].id}`
	}));
	const stay = {
		'data-sveltekit-replacestate': true as const,
		'data-sveltekit-noscroll': true as const,
		'data-sveltekit-keepfocus': true as const
	};
	function pickGroup(id: SettingsGroup['id']) {
		const group = SETTINGS.find((item) => item.id === id)!;
		press(group, group.sections[0].id);
	}
	/** A press on a link, also on the one that is open already. */
	function press(group: SettingsGroup, section: SettingsSection) {
		error = '';
		successMsg = '';
		if (section === place.section) show(group, section);
	}
</script>

<div class="page">
<div id="settings-top" class="scroll-mt-4 md:scroll-mt-6"><PageHead title="Settings" /></div>

<!-- Groups, the sections of the open one and the messages: in view also far down the page -->
<div class="sticky -top-4 z-20 -mx-4 flex flex-col gap-1.5 bg-background px-4 py-2 md:-top-6 md:-mx-6 md:px-6">
	<Tabs label="Settings" items={groups} current={open} onpick={pickGroup} link={stay} />
	<nav aria-label="{place.group.label}: sections" class="flex flex-wrap gap-x-1">
		{#each place.group.sections as section (section.id)}
			{@const on = section.id === place.section}
			<a
				href="/settings?tab={section.id}"
				aria-current={on ? 'true' : undefined}
				{...stay}
				onclick={() => press(place.group, section.id)}
				class="inline-flex min-h-11 items-center rounded-pill px-3.5 text-sm transition-colors hover:bg-card hover:text-foreground {on
					? 'font-semibold text-foreground'
					: 'text-muted-foreground'}"
			>
				{section.label}
			</a>
		{/each}
	</nav>
	{#if error}<Notice kind="bad" onclose={() => (error = '')}>{error}</Notice>{/if}
	{#if successMsg}<Notice kind="good" onclose={() => (successMsg = '')}>{successMsg}</Notice>{/if}
</div>

<!--
	Every section stays mounted; only the open group is visible. The `hidden`
	attribute keeps the other groups out of the a11y tree and tab order, while
	preserving each section's $state (incl. unsaved edits) and running its loaders
	exactly once at page load.
-->
<div bind:this={content} class="min-w-0 pb-16">
	<div hidden={open !== 'you'}>
		<div class="page">
			<div class="scroll-mt-36" id="section-profile"><ProfileTab bind:error bind:successMsg /></div>
			<div class="scroll-mt-36" id="section-criteria"><CriteriaTab /></div>
			<div class="scroll-mt-36" id="section-answers"><AnswersTab /></div>
		</div>
	</div>
	<div hidden={open !== 'search'}>
		<div class="page">
			<div class="scroll-mt-36" id="section-search"><SearchTab bind:error bind:successMsg /></div>
			<div class="page scroll-mt-36" id="section-sites">
				<SitesTab bind:error refreshKey={sitesRefreshKey} />
				<SessionSites active={open === 'search'} />
			</div>
			<div class="scroll-mt-36" id="section-sources"><SourcesTab bind:error /></div>
			<div class="scroll-mt-36" id="section-monitor"><MonitorTab bind:error /></div>
		</div>
	</div>
	<div hidden={open !== 'automation'}>
		<div class="page">
			<div class="scroll-mt-36" id="section-autopilot"><AutopilotTab /></div>
			<div class="scroll-mt-36" id="section-form-model"><FormModelTab /></div>
			<div class="scroll-mt-36" id="section-phone"><PhonePage active={open === 'automation'} /></div>
		</div>
	</div>
	<div hidden={open !== 'system'}>
		<div class="page">
			<div class="scroll-mt-36" id="section-integrations"><IntegrationsTab /></div>
			<div class="scroll-mt-36" id="section-system"><SystemTab /></div>
		</div>
	</div>
</div>
</div>
