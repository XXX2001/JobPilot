<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';

	// The dedicated JobPilot Chrome: opened here, logged into by hand, once per site.
	let browser = $state<{
		running: boolean;
		sessions: Record<string, string>;
		view_url?: string | null;
		view_password_hint?: string;
	} | null>(null);
	const names: Record<string, string> = { google: 'Google', linkedin: 'LinkedIn', indeed: 'Indeed', wttj: 'Welcome to the Jungle' };
	const states: Record<string, string> = { signed_in: 'signed in', signed_out: 'signed out' };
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
			error = e.message ?? 'Could not reach the JobPilot browser';
		} finally {
			busy = false;
		}
	}
</script>

<div class="space-y-4">
	<p class="text-sm text-muted-foreground">
		JobPilot uses its own Chrome window, separate from your everyday browser: your applications
		browser. Open it and sign in to Google (Gmail) there, plus an employer's application site
		when a form asks for it.
		You do this once; the logins are kept. JobPilot uses the Google login for "Sign in with Google"
		on job sites and to read their verification emails.
	</p>
	<p class="text-sm text-muted-foreground">Sign in there too on each job site that you switched on.</p>
	<div class="flex items-center gap-2">
		{#if browser?.view_url}
			<a
				href={browser.view_url}
				target="_blank"
				rel="noopener"
				onclick={() => { void call('POST'); }}
				class="text-xs px-3 py-1.5 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
			>Open the Chrome view</a>
		{:else}
			<button
				onclick={() => call('POST')}
				disabled={busy}
				class="text-xs px-3 py-1.5 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors disabled:opacity-50"
			>
				Open the JobPilot browser
			</button>
		{/if}
		<button
			onclick={() => call('GET')}
			disabled={busy}
			class="text-xs px-3 py-1.5 rounded-md border border-border hover:bg-accent transition-colors disabled:opacity-50"
		>
			Check logins
		</button>
	</div>
	{#if browser?.view_url}
		<p class="text-xs text-muted-foreground">
			The Chrome view password is in
			<code>{browser.view_password_hint ?? 'data/chrome-view.password'}</code> on the Docker host.
		</p>
	{/if}
	{#if error}
		<p class="text-xs text-red-400">{error}</p>
	{/if}
	{#if browser}
		<div class="p-3 bg-muted/40 border border-border rounded-lg text-xs space-y-1">
			<p>Browser: {browser.running ? 'running' : 'not running'}</p>
			{#each Object.entries(browser.sessions ?? {}) as [site, state]}
				<p class={state === 'signed_in' ? 'text-green-400' : 'text-muted-foreground'}>
					{names[site] ?? site}: {states[state] ?? 'unknown, look at its tab'}
				</p>
			{/each}
		</div>
	{/if}
</div>
