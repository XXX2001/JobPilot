<script lang="ts">
	import { apiFetch } from '$lib/api';
	import BrowserLogins from '$lib/components/BrowserLogins.svelte';
	import type { JobSitePasswordStatus } from '$lib/types/api';
	import type { SignedInSites } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';

	// The tabs of Settings stay mounted: load only once this one is shown.
	let { active }: { active: boolean } = $props();

	type Site = 'linkedin' | 'indeed' | 'wttj';
	const prohibits = 'prohibits automation and may restrict or close your account.';
	const rows: { key: Site; label: string; note: string }[] = [
		{ key: 'linkedin', label: 'LinkedIn', note: `LinkedIn ${prohibits}` },
		{ key: 'indeed', label: 'Indeed', note: `Indeed ${prohibits}` },
		{ key: 'wttj', label: 'Welcome to the Jungle', note: 'JobPilot fills its forms with your account.' }
	];
	let sites = $state<SignedInSites | null>(null);
	let password = $state<JobSitePasswordStatus | null>(null);
	let started = false;
	let busy = $state(false);
	let error = $state('');

	async function attempt(work: () => Promise<void>) {
		busy = true;
		error = '';
		try {
			await work();
		} catch (e) {
			error = errorText(e);
		} finally {
			busy = false;
		}
	}
	const load = () =>
		attempt(async () => {
			sites = null; // an old answer must not look like the present state
			sites = await apiFetch<SignedInSites>('/api/browser/signed-in-sites');
			password = await apiFetch<JobSitePasswordStatus>('/api/settings/job-site-password');
		});
	const toggle = (key: Site) =>
		attempt(async () => {
			sites = await apiFetch<SignedInSites>('/api/browser/signed-in-sites', {
				method: 'PUT',
				body: JSON.stringify({ [key]: !sites?.[key] })
			});
		});
	const generate = () =>
		attempt(async () => {
			password = await apiFetch<JobSitePasswordStatus>('/api/settings/job-site-password/generate', {
				method: 'POST'
			});
		});
	$effect(() => {
		if (active && !started) {
			started = true;
			void load();
		}
	});
</script>

<section class="mt-8 rounded-2xl border border-border/50 bg-card/40 p-4 sm:p-6 shadow-sm space-y-4">
	<h2 class="text-xl font-semibold font-heading">Job sites in your own session</h2>
	<p class="text-sm text-muted-foreground">When a site is on, JobPilot may open, read and click its pages in the JobPilot Chrome with your account. While a site is off, paste the employer's own link and JobPilot fills that form. A switch counts at once and replaces SIGNED_IN_SITES from .env.</p>
	<p class="text-sm text-muted-foreground">The switches in Job Sources above are separate: they control the search without an account. The Monitor tab has its own list of sources.</p>
	{#if error}<p role="alert" class="text-sm rounded-lg border border-destructive/30 bg-destructive/10 p-3">{error}</p>{/if}
	{#each rows as site}
		{@const enabled = sites?.[site.key] ?? null}
		<div class="flex items-center justify-between gap-4 rounded-xl border border-border/60 bg-background/50 p-4">
			<div class="min-w-0 space-y-1">
				<p class="text-sm font-medium">{site.label} <span class="text-xs font-normal text-muted-foreground">{enabled === null ? 'Not known' : enabled ? 'On' : 'Off'}</span></p>
				<p id={`session-${site.key}-note`} class="text-xs text-muted-foreground">{site.note}</p>
			</div>
			<button type="button" role="switch" disabled={busy || enabled === null} aria-checked={enabled === true} onclick={() => toggle(site.key)} aria-label={`${site.label} in your own session`} aria-describedby={`session-${site.key}-note`} class="relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border-2 border-transparent disabled:opacity-50 {enabled ? 'bg-primary' : 'bg-muted-foreground/30'}"><span class="inline-block h-5 w-5 rounded-full bg-white shadow {enabled ? 'translate-x-5' : 'translate-x-0'}"></span></button>
		</div>
	{/each}
	<button type="button" disabled={busy} onclick={load} class="text-sm font-medium px-4 py-2.5 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50">Check again</button>
</section>

<section class="mt-8 rounded-2xl border border-border/50 bg-card/40 p-4 sm:p-6 shadow-sm space-y-4">
	<h2 class="text-xl font-semibold font-heading">Sign-ins and password for employer sites</h2>
	{#if active}<BrowserLogins />{/if}
	<p class="text-sm text-muted-foreground">Where an employer's site has no Google sign-in, JobPilot creates one account there with your email address and this password.</p>
	<p class="text-sm text-muted-foreground">To finish a sign-up, JobPilot looks for the code or link among your unread Gmail messages. If the list does not show it, JobPilot opens the message from that site, and Gmail then marks it as read.</p>
	{#if password?.set}
		<p role="status" class="text-sm">Job-site password: saved. <a href="/onboarding" class="text-primary hover:underline">Replace it</a></p>
	{:else if password}
		<p role="status" class="text-sm">Job-site password: not set. <a href="/onboarding" class="text-primary hover:underline">Enter your own</a> or let JobPilot make one.</p>
		<button type="button" disabled={busy} onclick={generate} class="text-sm font-medium px-4 py-2.5 rounded-lg border border-border/60 hover:bg-accent disabled:opacity-50">Generate a strong password</button>
		<p class="text-xs text-muted-foreground">It is stored encrypted on this computer and never shown. To sign in yourself on such a site, use its "Forgot password".</p>
	{/if}
</section>
