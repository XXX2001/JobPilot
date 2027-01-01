<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Button, Chip, Fold } from '$lib/components/ui';

	// The dedicated JobPilot Chrome: opened here, logged into by hand, once per site.
	let browser = $state<{
		running: boolean;
		sessions: Record<string, string>;
		view_url?: string | null;
		view_password_hint?: string;
	} | null>(null);
	const names: Record<string, string> = { google: 'Google', linkedin: 'LinkedIn', indeed: 'Indeed', wttj: 'Welcome to the Jungle' };
	const states: Record<string, string> = { signed_in: 'signed in', signed_out: 'signed out' };
	const unseen = $derived(Object.entries(browser?.sessions ?? {}).filter(([, state]) => !(state in states)).map(([site]) => names[site] ?? site));
	let busy = $state(true);
	let error = $state('');

	onMount(() => { void call('GET'); });

	async function call(method: 'GET' | 'POST') {
		busy = true;
		error = '';
		try {
			browser = await apiFetch(method === 'POST' ? '/api/browser/open' : '/api/browser/status', {
				method
			});
		} catch (e: any) {
			error = errorText(e);
		} finally {
			busy = false;
		}
	}
</script>

<div class="min-w-0 space-y-3.5">
	<p class="max-w-[72ch] text-base">
		Sign in with <code>./jobpilot setup</code> to Google, to each job site that you switched on and to
		an employer's application site when a form asks for it. The logins are kept.
	</p>
	<Fold>
		<p class="max-w-[72ch] text-muted-foreground">
			JobPilot uses its own Chrome window, separate from your everyday browser: your applications
			browser. Google refuses a sign-in in the window that JobPilot controls. JobPilot uses the
			Google login for "Sign in with Google" on job sites and to read their verification emails.
			With Docker, use the Chrome view.
		</p>
	</Fold>
	<div class="flex flex-wrap items-center gap-2">
		{#if browser?.view_url}
			<Button href={browser.view_url} target="_blank" rel="noopener" onclick={() => { void call('POST'); }}>
				Open the Chrome view
			</Button>
		{:else}
			<Button disabled={busy} onclick={() => call('POST')}>Open the JobPilot browser</Button>
		{/if}
		<Button disabled={busy} onclick={() => call('GET')}>Check logins</Button>
	</div>
	{#if browser?.view_url}
		<p class="text-xs text-muted-foreground">
			The Chrome view password is in
			<code class="break-all">{browser.view_password_hint ?? 'data/chrome-view.password'}</code> on the Docker host.
		</p>
	{/if}
	{#if error}
		<p role="alert" class="text-sm text-red-600 dark:text-red-400">{error}</p>
	{/if}
	{#if browser}
		<div class="space-y-2 text-sm">
			<p>Browser: {browser.running ? 'running' : 'not running'}</p>
			{#each Object.entries(browser.sessions ?? {}).filter(([, state]) => state in states) as [site, state]}
				<p class="flex items-center gap-2">
					<Chip tone={state === 'signed_in' ? 'good' : 'plain'}>{names[site] ?? site}: {states[state]}</Chip>
				</p>
			{/each}
			{#if unseen.length}
				<p class="text-muted-foreground">Sign-in cannot be detected for: {unseen.join(', ')}.</p>
			{/if}
		</div>
	{/if}
</div>
