<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { BrowserStatus, SetupStatus } from '$lib/types/api';
	import type { FormModelStatus, PrepareQueue } from '$lib/types/assist';
	import { groupRequests } from '$lib/utils/prepare';
	import { needsUserAction } from '$lib/utils/trackerColumns';

	// "Am I ready to apply?" at a glance: each item is done, or names the one thing to do.
	type Item = { label: string; ok: boolean; hint: string; href?: string };
	let items = $state<Item[]>([]);
	let busy = $state(true);
	let error = $state('');
	let signedIn = $state(false);
	let forms = $state('');
	let formModel = $state<FormModelStatus | null>(null);
	/** The profile e-mail, set only when JobPilot reads the mailbox of another account. */
	let otherMailbox = $state('');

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
			// Without it only the two chips about forms are missing.
			apiFetch<PrepareQueue>('/api/prepare').catch(() => null)
		]);
		const { ready, questions, signin, failed } = groupRequests(queue?.requests ?? []);
		// A form that stopped may still have been sent: only the owner can tell.
		const unclear = failed.filter((row) => needsUserAction(row.application_status ?? ''));
		const toFinish = questions.length + signin.length + unclear.length;
		forms = [
			ready.length ? `${ready.length} ready to send` : '',
			toFinish ? `${toFinish} to finish` : ''
		]
			.filter(Boolean)
			.join(', ');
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
				href: '/settings'
			},
			{
				label: 'AI provider',
				ok: setup.llm_key_set,
				hint: 'Log in to Claude Code or Codex',
				href: '/settings'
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
	<p role="status" class="text-muted-foreground mb-6 text-xs">Checking…</p>
{:else if items.length || error}
	<div class="mb-6 flex flex-wrap gap-2" aria-label="Setup status">
		{#if forms}
			<a
				href="/queue"
				class="border-primary/50 bg-primary/10 text-primary hover:bg-primary/20 rounded-full border px-3 py-1 text-xs font-medium"
			>
				Forms: {forms} →
			</a>
		{/if}
		{#each items as item}
			{#if item.ok}
				<span
					class="rounded-full border border-green-500/30 bg-green-500/10 px-3 py-1 text-xs text-green-400"
				>
					✓ {item.label}
				</span>
			{:else if !item.href}
				<span
					class="rounded-full border border-yellow-500/40 bg-yellow-500/10 px-3 py-1 text-xs text-yellow-400"
				>
					{item.hint}
				</span>
			{:else}
				<a
					href={item.href}
					class="rounded-full border border-yellow-500/40 bg-yellow-500/10 px-3 py-1 text-xs text-yellow-400 hover:bg-yellow-500/20"
				>
					{item.hint} →
				</a>
			{/if}
		{/each}
		{#if !signedIn}
			<button
				onclick={() => refresh(true)}
				disabled={busy}
				class="border-border hover:bg-accent rounded-full border px-3 py-1 text-xs disabled:opacity-50"
			>
				Open sign-in pages
			</button>
			<button
				onclick={() => refresh()}
				disabled={busy}
				class="border-border hover:bg-accent rounded-full border px-3 py-1 text-xs disabled:opacity-50"
			>
				Refresh
			</button>
		{/if}
		{#if otherMailbox}
			<p role="alert" class="w-full text-xs text-yellow-400">
				Forms give {otherMailbox}, but JobPilot reads the mailbox of another account: codes and
				answers will not be seen.
			</p>
		{/if}
		{#if formModel?.filling}
			<p class="text-muted-foreground w-full text-xs">Forms are filled by: {formModel.filling}</p>
		{/if}
		{#if formModel?.warning}
			<p role="alert" class="w-full text-xs text-yellow-400">
				{formModel.warning} <a href="/settings?tab=form-model" class="underline">Form model settings</a>
			</p>
		{/if}
		{#if error}
			<p role="alert" class="w-full text-xs text-red-400">{error}</p>
		{/if}
	</div>
{/if}
