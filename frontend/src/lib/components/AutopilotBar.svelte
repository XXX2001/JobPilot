<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { AutopilotStatus } from '$lib/types/assist';
	import { pickHint, stateText } from '$lib/utils/autopilot';
	import { errorText } from '$lib/utils/formModel';

	/** Says that JobPilot works by itself, with the way to stop it. Shown at the Prepare and Send levels only. */
	let status = $state<AutopilotStatus | null>(null);
	let busy = $state(false);
	let error = $state('');

	async function load() {
		try { status = await apiFetch<AutopilotStatus>('/api/autopilot'); error = ''; }
		catch (e) { error = `The state of Autopilot could not be read. ${errorText(e)}`; }
	}
	async function pause(paused: boolean) {
		busy = true;
		error = '';
		try {
			status = await apiFetch<AutopilotStatus>('/api/autopilot/pause', { method: 'POST', body: JSON.stringify({ paused }) });
		} catch (e) { error = errorText(e); }
		finally { busy = false; }
	}
	onMount(load);
</script>

<svelte:window onfocus={load} />

{#if error || (status && (status.stage === 'prepare' || status.stage === 'send'))}
	<div class="border-border bg-card mb-4 max-w-3xl rounded-lg border px-4 py-3 text-xs">
		{#if status && (status.stage === 'prepare' || status.stage === 'send')}
			<div class="flex flex-wrap items-center gap-3">
				<p role="status" class="min-w-0 flex-1 break-words">
					{stateText(status)} <a href="/settings?tab=autopilot" class="text-primary hover:underline">Settings</a>
				</p>
				<button type="button" disabled={busy} onclick={() => status && pause(!status.paused)} class="border-border hover:bg-accent rounded-md border px-3 py-2 font-medium disabled:opacity-50 sm:py-1.5">
					{status.paused ? 'Resume' : 'Pause'}
				</button>
			</div>
			{#if pickHint(status)}
				<p class="mt-1 break-words text-amber-600 dark:text-amber-400">{pickHint(status)}</p>
			{/if}
		{/if}
		{#if error}<p role="alert" class="break-words text-red-600 dark:text-red-400">{error}</p>{/if}
	</div>
{/if}
