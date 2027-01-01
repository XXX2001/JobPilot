<script lang="ts">
	import { apiFetch } from '$lib/api';
	import { Fold } from '$lib/components/ui';
	import type { TraceStep } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';
	import { traceLine } from '$lib/utils/prepare';

	/** What the form driver did for one request, read when the owner opens the list. */
	let { requestId, steps: count = 0 }: { requestId: number; steps?: number } = $props();

	let open = $state(false);
	let steps = $state<TraceStep[] | null>(null);
	let error = $state('');

	async function load() {
		try {
			steps = (await apiFetch<{ steps: TraceStep[] }>(`/api/prepare/${requestId}/trace`)).steps ?? [];
			error = '';
		} catch (e) {
			error = errorText(e);
		}
	}
	// A form that is still being filled gets new steps: read again when the count moves.
	$effect(() => {
		void count;
		if (open) load();
	});
</script>

<Fold label="What it did{count ? ` (${count} step${count === 1 ? '' : 's'})` : ''}" bind:open>
	{#if error}
		<p role="alert" class="break-words text-red-600 dark:text-red-400">{error}</p>
	{:else if steps === null}
		<p class="text-muted-foreground">Reading…</p>
	{:else if !steps.length}
		<p class="text-muted-foreground">No step is recorded for this form.</p>
	{:else}
		<ol class="list-decimal space-y-1 pl-5 text-xs text-muted-foreground">
			{#each steps as step (step.n)}
				<li class="break-words">{traceLine(step)}</li>
			{/each}
		</ol>
	{/if}
</Fold>
