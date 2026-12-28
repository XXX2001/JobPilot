<script lang="ts">
	import { AlertCircle, CheckCircle2, Globe, User, Search, Code, Cpu, X, Plug, Activity, Bot, ListChecks, MessageSquareText, Send } from 'lucide-svelte';
	import ProfileTab from '$lib/components/settings/ProfileTab.svelte';
	import SearchTab from '$lib/components/settings/SearchTab.svelte';
	import CriteriaTab from '$lib/components/settings/CriteriaTab.svelte';
	import FormModelTab from '$lib/components/settings/FormModelTab.svelte';
	import AutopilotTab from '$lib/components/settings/AutopilotTab.svelte';
	import AnswersTab from '$lib/components/settings/AnswersTab.svelte';
	import { page } from '$app/state';
	import { apiFetch } from '$lib/api';
	import { errorText } from '$lib/utils/formModel';
	import SitesTab from '$lib/components/settings/SitesTab.svelte';
	import SourcesTab from '$lib/components/settings/SourcesTab.svelte';
	import MonitorTab from '$lib/components/settings/MonitorTab.svelte';
	import IntegrationsTab from '$lib/components/settings/IntegrationsTab.svelte';
	import SystemTab from '$lib/components/settings/SystemTab.svelte';

	type TabId = 'profile' | 'search' | 'criteria' | 'form-model' | 'autopilot' | 'answers' | 'sites' | 'sources' | 'monitor' | 'integrations' | 'system';
	const tabs: [TabId, string, typeof User][] = [
		['profile', 'Profile', User],
		['search', 'Search', Search],
		['criteria', 'Criteria', ListChecks],
		['form-model', 'Form model', Bot],
		['autopilot', 'Autopilot', Send],
		['answers', 'Answers', MessageSquareText],
		['sites', 'Sites', Globe],
		['sources', 'Sources', Code],
		['monitor', 'Monitor', Activity],
		['integrations', 'Integrations', Plug],
		['system', 'System', Cpu]
	];

	/** A link such as /settings?tab=form-model opens that tab. */
	const asked = page.url.searchParams.get('tab');
	let activeTab = $state<TabId>(tabs.find(([tab]) => tab === asked)?.[0] ?? 'profile');
	let error = $state('');
	let successMsg = $state('');
	// Bumped to ask the (always-mounted) Sites tab to reload after a credential
	// session is cleared, mirroring the original page's clearSession -> loadSites().
	let sitesRefreshKey = $state(0);
	let sessionSites = $state<Record<string, boolean> | null>(null);
	let browserChecked = $state(false);
	let browserLoading = $state(false);
	let browserError = $state('');
	async function checkBrowser() {
		browserLoading = true;
		browserError = '';
		try { sessionSites = await apiFetch<Record<string, boolean>>('/api/browser/signed-in-sites'); }
		catch (e) { sessionSites = null; browserError = errorText(e); }
		finally { browserLoading = false; }
	}
	$effect(() => {
		if (activeTab === 'sites' && !browserChecked) {
			browserChecked = true;
			checkBrowser();
		}
	});
</script>

<style>
	@import url('https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700&display=swap');

	.font-heading {
		font-family: 'Outfit', sans-serif;
	}
</style>

<!-- Header -->
<div class="mb-8 mt-2">
	<h1 class="text-3xl font-bold tracking-tight bg-gradient-to-r from-foreground to-foreground/60 bg-clip-text text-transparent font-heading">Settings</h1>
	<p class="text-sm text-muted-foreground mt-1.5 max-w-2xl leading-relaxed">Configure your profile, job search preferences, integrations, and system setup.</p>
</div>

<!-- Tabs -->
<div class="flex flex-wrap p-1.5 bg-muted/30 border border-border/40 rounded-xl mb-8 w-fit shadow-sm backdrop-blur-md">
	{#each tabs as [tab, label, Icon]}
		<button
			onclick={() => { activeTab = tab; error = ''; successMsg = ''; }}
			class="relative flex items-center gap-2 text-sm px-4 py-2 rounded-lg transition-all duration-300 {activeTab === tab
				? 'text-foreground font-medium bg-background shadow-sm border border-border/50'
				: 'text-muted-foreground hover:text-foreground hover:bg-muted/50 border border-transparent'}"
		>
			<Icon size={16} class="transition-colors {activeTab === tab ? 'text-primary' : 'text-muted-foreground/70'}" />
			{label}
		</button>
	{/each}
</div>

<!-- Messages -->
<div class="max-w-3xl">
	{#if error}
		<div role="alert" class="flex items-center gap-3 text-sm text-red-400 bg-red-500/10 border border-red-500/20 rounded-xl px-4 py-3 mb-6 shadow-sm animate-in fade-in zoom-in-95 duration-200">
			<AlertCircle size={18} class="flex-shrink-0" />
			<span class="flex-1 font-medium">{error}</span>
			<button onclick={() => (error = '')} class="p-1.5 hover:bg-red-500/20 rounded-md transition-colors"><X size={14} /></button>
		</div>
	{/if}
	{#if successMsg}
		<div role="status" class="flex items-center gap-3 text-sm text-green-400 bg-green-500/10 border border-green-500/20 rounded-xl px-4 py-3 mb-6 shadow-sm animate-in fade-in zoom-in-95 duration-200">
			<CheckCircle2 size={18} class="flex-shrink-0" />
			<span class="flex-1 font-medium">{successMsg}</span>
			<button onclick={() => (successMsg = '')} class="p-1.5 hover:bg-green-500/20 rounded-md transition-colors"><X size={14} /></button>
		</div>
	{/if}
</div>

<!--
	All tab components stay mounted; only the active one is visible. The `hidden`
	attribute keeps inactive tabs out of the a11y tree and tab order, while
	preserving each tab's $state (incl. unsaved edits) and running its loaders
	exactly once at page load — matching the original single-page behavior.
-->
<div class="max-w-3xl pb-16">
	<div hidden={activeTab !== 'profile'}><ProfileTab bind:error bind:successMsg /></div>
	<div hidden={activeTab !== 'search'}><SearchTab bind:error bind:successMsg /></div>
	<div hidden={activeTab !== 'criteria'}><CriteriaTab /></div>
	<div hidden={activeTab !== 'form-model'}><FormModelTab /></div>
	<div hidden={activeTab !== 'autopilot'}><AutopilotTab /></div>
	<div hidden={activeTab !== 'answers'}><AnswersTab /></div>
	<div hidden={activeTab !== 'sites'}>
		<SitesTab bind:error refreshKey={sitesRefreshKey} />
		<section class="mt-8 rounded-2xl border border-border/50 bg-card/40 p-4 sm:p-6 shadow-sm space-y-4">
			<h2 class="text-xl font-semibold font-heading">LinkedIn and Indeed in your own session</h2>
			<p class="text-sm text-muted-foreground">Off by default. When a site is on, JobPilot may open, read and click its pages in the JobPilot Chrome with your account. Both sites prohibit automation and may restrict or close your account. While a site is off, paste the employer's own link and JobPilot fills that form.</p>
			<p class="text-sm text-muted-foreground break-words">This is set on the computer that runs JobPilot: write SIGNED_IN_SITES=linkedin, SIGNED_IN_SITES=indeed or SIGNED_IN_SITES=linkedin,indeed in .env and restart JobPilot. Leave it empty to keep both off.</p>
			<p class="text-sm text-muted-foreground">The switches in Job Sources above are separate: they control the search without an account. The Monitor tab has its own list of sources.</p>
			{#if browserLoading}<p role="status" class="text-sm text-muted-foreground animate-pulse">Checking…</p>{/if}
			{#if browserError}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{browserError}</p>{/if}
			{#each [{ key: 'linkedin', label: 'LinkedIn' }, { key: 'indeed', label: 'Indeed' }].map((site) => ({ ...site, enabled: sessionSites?.[site.key] ?? null })) as site}
				<div class="flex items-center justify-between gap-4 rounded-xl border border-border/60 bg-background/50 p-4">
					<div class="min-w-0 space-y-1">
						<p class="text-sm font-medium">{site.label}</p>
						<p id={`session-${site.key}-state`} class="text-xs text-muted-foreground">{site.enabled === null ? 'Not known' : site.enabled ? 'On' : 'Off'}</p>
					</div>
					{#if site.enabled === null}
						<button type="button" disabled aria-label={`${site.label}: not known`} aria-describedby={`session-${site.key}-state`} class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border-2 border-transparent bg-muted-foreground/30 opacity-50"><span class="inline-block h-5 w-5 rounded-full bg-white shadow"></span></button>
					{:else}
						<button type="button" role="switch" disabled aria-checked={site.enabled} aria-label={`${site.label} in your own session`} aria-describedby={`session-${site.key}-state`} class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border-2 border-transparent {site.enabled ? 'bg-primary' : 'bg-muted-foreground/30'}"><span class="inline-block h-5 w-5 rounded-full bg-white shadow {site.enabled ? 'translate-x-5' : 'translate-x-0'}"></span></button>
					{/if}
				</div>
			{/each}
			<button type="button" disabled={browserLoading} onclick={checkBrowser} class="text-sm font-medium px-4 py-2.5 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50">Check again</button>
		</section>
	</div>
	<div hidden={activeTab !== 'sources'}><SourcesTab bind:error /></div>
	<div hidden={activeTab !== 'monitor'}><MonitorTab bind:error /></div>
	<div hidden={activeTab !== 'integrations'}><IntegrationsTab /></div>
	<div hidden={activeTab !== 'system'}><SystemTab /></div>
</div>
