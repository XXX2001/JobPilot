<script lang="ts">
	import { apiFetch } from '$lib/api';
	import BrowserLogins from '$lib/components/BrowserLogins.svelte';
	import { Button, Card, Fold, Notice, Row, Rows } from '$lib/components/ui';
	import Switch from './Switch.svelte';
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

<Card title="Job sites in your own session">
	<p class="max-w-[72ch] text-sm text-muted-foreground">When a site is on, JobPilot may open, read and click its pages in the JobPilot Chrome with your account.</p>
	{#if error}<Notice kind="bad">{error}</Notice>{/if}
	<Rows>
		{#each rows as site (site.key)}
			{@const enabled = sites?.[site.key] ?? null}
			<Row title={site.label}>
				{#snippet sub()}<span id={`session-${site.key}-note`}>{site.note}</span>{/snippet}
				{#snippet side()}{enabled === null ? 'Not known' : enabled ? 'On' : 'Off'}{/snippet}
				{#snippet actions()}
					<Switch on={enabled === true} disabled={busy || enabled === null} onclick={() => toggle(site.key)} aria-label={`${site.label} in your own session`} aria-describedby={`session-${site.key}-note`} />
				{/snippet}
			</Row>
		{/each}
	</Rows>
	<Fold>
		<p class="max-w-[72ch] text-muted-foreground">While a site is off, paste the employer's own link and JobPilot fills that form. A switch counts at once and replaces SIGNED_IN_SITES from .env. The switches in Job Sources above are separate: they control the search without an account. Monitor below has its own list of sources.</p>
	</Fold>
	<div><Button disabled={busy} onclick={load}>Check again</Button></div>
</Card>

<Card title="Sign-ins and password for employer sites">
	<p class="max-w-[72ch] text-sm text-muted-foreground">Where an employer's site has no Google sign-in, JobPilot creates one account there with your email address and this password.</p>
	{#if password?.set}
		<p role="status" class="text-sm">Job-site password: saved. <a href="/onboarding" class="inline-flex min-h-11 items-center text-primary hover:underline">Replace it</a></p>
	{:else if password}
		<p role="status" class="text-sm">Job-site password: not set. <a href="/onboarding" class="inline-flex min-h-11 items-center text-primary hover:underline">Enter your own</a> or let JobPilot make one.</p>
		<div><Button disabled={busy} onclick={generate}>Generate a strong password</Button></div>
		<p class="text-xs text-muted-foreground">It is stored encrypted on this computer and never shown. To sign in yourself on such a site, use its "Forgot password".</p>
	{/if}
	{#if active}<BrowserLogins />{/if}
	<Fold label="How a sign-up is finished">
		<p class="max-w-[72ch] text-muted-foreground">To finish a sign-up, JobPilot looks for the code or link among your unread Gmail messages. If the list does not show it, JobPilot opens the message from that site, and Gmail then marks it as read.</p>
	</Fold>
</Card>
