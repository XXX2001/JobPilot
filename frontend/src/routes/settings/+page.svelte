<script lang="ts">
	import { AlertCircle, CheckCircle2, X } from 'lucide-svelte';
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
	/** A press on a link, also on the one that is open already. */
	function press(group: SettingsGroup, section: SettingsSection) {
		error = '';
		successMsg = '';
		if (section === place.section) show(group, section);
	}
</script>

<!-- Header -->
<div id="settings-top" class="mb-6 scroll-mt-4 md:scroll-mt-6">
	<h1 class="text-3xl font-semibold tracking-tight">Settings</h1>
</div>

<!-- Groups, and the sections of the open one -->
<nav aria-label="Settings" class="mb-3 flex w-fit max-w-full gap-1 rounded-xl bg-card p-1">
	{#each SETTINGS as group (group.id)}
		<a
			href="/settings?tab={group.sections[0].id}"
			data-sveltekit-replacestate
			data-sveltekit-noscroll
			aria-current={open === group.id ? 'page' : undefined}
			onclick={() => press(group, group.sections[0].id)}
			class="rounded-lg px-3 py-2 text-sm transition-colors sm:px-4 {open === group.id
				? 'bg-accent font-semibold text-foreground'
				: 'text-muted-foreground hover:text-foreground'}"
		>
			{group.label}
		</a>
	{/each}
</nav>
<nav aria-label="{place.group.label}: sections" class="mb-6 flex flex-wrap gap-x-1 px-1">
	{#each place.group.sections as section (section.id)}
		<a
			href="/settings?tab={section.id}"
			data-sveltekit-replacestate
			data-sveltekit-noscroll
			onclick={() => press(place.group, section.id)}
			class="rounded-lg px-3 py-1.5 text-sm text-muted-foreground transition-colors hover:bg-card hover:text-foreground"
		>
			{section.label}
		</a>
	{/each}
</nav>

<!-- Messages: in view also when Save was pressed far down the page -->
<div class="sticky top-0 z-20 max-w-4xl">
	{#if error}
		<div role="alert" class="flex items-center gap-3 text-sm text-red-400 bg-popover border border-red-500/40 rounded-xl px-4 py-3 mb-4 shadow-lg animate-in fade-in zoom-in-95 duration-200">
			<AlertCircle size={18} class="flex-shrink-0" />
			<span class="flex-1 font-medium">{error}</span>
			<button onclick={() => (error = '')} aria-label="Dismiss" class="p-1.5 hover:bg-red-500/20 rounded-md transition-colors"><X size={14} /></button>
		</div>
	{/if}
	{#if successMsg}
		<div role="status" class="flex items-center gap-3 text-sm text-green-400 bg-popover border border-green-500/40 rounded-xl px-4 py-3 mb-4 shadow-lg animate-in fade-in zoom-in-95 duration-200">
			<CheckCircle2 size={18} class="flex-shrink-0" />
			<span class="flex-1 font-medium">{successMsg}</span>
			<button onclick={() => (successMsg = '')} aria-label="Dismiss" class="p-1.5 hover:bg-green-500/20 rounded-md transition-colors"><X size={14} /></button>
		</div>
	{/if}
</div>

<!--
	Every section stays mounted; only the open group is visible. The `hidden`
	attribute keeps the other groups out of the a11y tree and tab order, while
	preserving each section's $state (incl. unsaved edits) and running its loaders
	exactly once at page load.
-->
<div bind:this={content} class="max-w-4xl pb-16">
	<div hidden={open !== 'you'} class="space-y-12">
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-profile"><ProfileTab bind:error bind:successMsg /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-criteria"><CriteriaTab /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-answers"><AnswersTab /></section>
	</div>
	<div hidden={open !== 'search'} class="space-y-12">
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-search"><SearchTab bind:error bind:successMsg /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-sites">
			<SitesTab bind:error refreshKey={sitesRefreshKey} />
			<SessionSites active={open === 'search'} />
		</section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-sources"><SourcesTab bind:error /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-monitor"><MonitorTab bind:error /></section>
	</div>
	<div hidden={open !== 'automation'} class="space-y-12">
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-autopilot"><AutopilotTab /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-form-model"><FormModelTab /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-phone"><PhonePage active={open === 'automation'} /></section>
	</div>
	<div hidden={open !== 'system'} class="space-y-12">
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-integrations"><IntegrationsTab /></section>
		<section class="scroll-mt-4 md:scroll-mt-6" id="section-system"><SystemTab /></section>
	</div>
</div>
