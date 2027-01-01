<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { BrowserStatus, SetupStatus } from '$lib/types/api';
	import type { FormModelStatus, PrepareQueue } from '$lib/types/assist';
	import { Button, Fold } from '$lib/components/ui';

	// "Am I ready to apply?" at a glance: each item is done, or names the one thing to do.
	type Item = { label: string; ok: boolean; hint: string; href?: string };
	let items = $state<Item[]>([]);
	let busy = $state(true);
	let error = $state('');
	let signedIn = $state(false);
	let formModel = $state<FormModelStatus | null>(null);
	/** The profile e-mail, set only when JobPilot reads the mailbox of another account. */
	let otherMailbox = $state('');

	const broken = $derived(items.filter((item) => !item.ok));

	async function load() {
		// On its own: asking your model server can take seconds.
		void apiFetch<FormModelStatus>('/api/form-model')
			.then((value) => (formModel = value))
			.catch(() => (formModel = null));
		void apiFetch<{ state: string; email: string | null }>('/api/browser/mailbox')
			.then((value) => (otherMailbox = value.state === 'other' ? (value.email ?? '') : ''))
			.catch(() => (otherMailbox = ''));
		const [browser, monitor, setup, queue] = await Promise.all([
			apiFetch<BrowserStatus>('/api/browser/status'),
			apiFetch<{ enabled: boolean; sources: unknown[] }>('/api/monitor/status'),
			apiFetch<SetupStatus>('/api/settings/status'),
			// Without it only the chip about the form model is missing.
			apiFetch<PrepareQueue>('/api/prepare').catch(() => null)
		]);
		// LinkedIn is listed by the server only when the owner switched it on.
		const linkedin = 'linkedin' in browser.logged_in;
		signedIn =
			browser.running &&
			!!browser.logged_in.google &&
			(!linkedin || !!browser.logged_in.linkedin);
		items = [
			...(browser.running
				? [
						{
							label: 'Google (Gmail)',
							ok: !!browser.logged_in.google,
							hint: 'Google (Gmail): not signed in. Run ./jobpilot setup'
						},
						...(linkedin
							? [
									{
										label: 'LinkedIn',
										ok: !!browser.logged_in.linkedin,
										hint: 'LinkedIn: not signed in. Run ./jobpilot setup'
									}
								]
							: [])
					]
				: [{ label: 'JobPilot Chrome', ok: false, hint: "JobPilot's Chrome is not running" }]),
			{
				label: `Watching ${monitor.sources.length} sources`,
				ok: monitor.enabled && monitor.sources.length > 0,
				hint: monitor.enabled ? 'Add a source' : 'Monitor is off',
				href: '/settings?tab=monitor'
			},
			{
				label: 'AI provider',
				ok: setup.llm_key_set,
				hint: 'Log in to Claude Code or Codex',
				href: '/settings?tab=system'
			},
			...(queue
				? [
						{
							label: 'Form model',
							ok: queue.enabled !== false,
							hint: 'Choose a form model',
							href: '/settings?tab=form-model'
						}
					]
				: []),
			{ label: 'CV', ok: setup.base_cv_uploaded, hint: 'Upload your CV', href: '/cv' }
		];
	}

	async function refresh(open = false) {
		busy = true;
		error = '';
		try {
			if (open) await apiFetch('/api/browser/open', { method: 'POST' });
			await load();
		} catch {
			error = 'Could not refresh setup status. Try again.';
		} finally {
			busy = false;
		}
	}

	onMount(() => {
		refresh();
	});
</script>

{#if busy && !items.length}
	<p role="status" class="flex min-h-11 items-center text-xs text-muted-foreground">Checking connections…</p>
{:else if items.length || error}
	<div class="flex min-w-0 flex-col items-start gap-1 {broken.length || otherMailbox || formModel?.warning || error || !signedIn ? 'basis-full' : ''}" role="group" aria-label="Setup status">
		{#if broken.length || !signedIn}
			<div class="flex flex-wrap items-center gap-2.5">
				{#each broken as item (item.label)}
					{#if !item.href}
						<span class="rounded-pill bg-amber-500/15 px-4 py-2.5 text-sm text-amber-400">{item.hint}</span>
					{:else}
						<a href={item.href} class="inline-flex min-h-11 items-center rounded-pill bg-amber-500/15 px-4 text-sm font-semibold text-amber-400">{item.hint}</a>
					{/if}
				{/each}
				{#if !signedIn}
					<Button {busy} onclick={() => refresh(true)}>Open sign-in pages</Button>
					<Button kind="quiet" disabled={busy} onclick={() => refresh()}>Refresh</Button>
				{/if}
			</div>
		{/if}
		{#if otherMailbox}
			<p role="alert" class="max-w-[72ch] text-sm text-amber-400">
				Forms give {otherMailbox}, but JobPilot reads the mailbox of another account: codes and
				answers will not be seen.
			</p>
		{/if}
		{#if formModel?.warning}
			<p role="alert" class="max-w-[72ch] text-sm text-amber-400">
				{formModel.warning} <a href="/settings?tab=form-model" class="inline-flex min-h-11 items-center underline">Form model settings</a>
			</p>
		{/if}
		{#if error}
			<p role="alert" class="text-sm text-red-400">{error}</p>
		{/if}
		{#if items.length > broken.length}
			<Fold label={broken.length ? 'Working connections' : 'Connections work'} count={items.length - broken.length}>
				<ul class="text-muted-foreground">
					{#each items.filter((item) => item.ok) as item (item.label)}
						<li>{item.label}</li>
					{/each}
				</ul>
				{#if formModel?.filling}
					<p class="text-muted-foreground">Forms are filled by: {formModel.filling}</p>
				{/if}
			</Fold>
		{/if}
	</div>
{/if}
