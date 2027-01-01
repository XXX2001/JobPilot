<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import type { AutopilotStatus } from '$lib/types/assist';
	import { pickHint, stateText } from '$lib/utils/autopilot';
	import { errorText } from '$lib/utils/formModel';
	import { Button } from '$lib/components/ui';

	/** Says that JobPilot works by itself, with the way to stop it. Shown at the Prepare and Send levels only. */
	let {
		status = $bindable(null)
	}: {
		/** For the page, which says when the next form starts. */
		status?: AutopilotStatus | null;
	} = $props();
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
	<div class="flex min-w-0 flex-col gap-1 rounded-card bg-card px-[18px] py-3.5 text-sm md:px-6">
		{#if status && (status.stage === 'prepare' || status.stage === 'send')}
			<div class="flex flex-wrap items-center gap-2.5">
				<p role="status" class="min-w-0 basis-full [overflow-wrap:anywhere] md:flex-1 md:basis-0">{stateText({ ...status, opens_at: null })}</p>
				<Button kind="quiet" href="/settings?tab=autopilot" class="order-1 md:order-none">Settings</Button>
				<Button disabled={busy} onclick={() => status && pause(!status.paused)}>{status.paused ? 'Resume' : 'Pause'}</Button>
			</div>
			{#if pickHint(status)}
				<p class="text-amber-400 [overflow-wrap:anywhere]">{pickHint(status)}</p>
			{/if}
		{/if}
		{#if error}<p role="alert" class="text-red-400 [overflow-wrap:anywhere]">{error}</p>{/if}
	</div>
{/if}
