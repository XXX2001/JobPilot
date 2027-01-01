<script lang="ts">
	import { ExternalLink } from 'lucide-svelte';

	/** Asks for the employer's application link of a job JobPilot may not open where it was found. */
	let {
		matchId,
		value = $bindable(''),
		problem = '',
		posting
	}: {
		matchId: number;
		value?: string;
		problem?: string;
		/** Where the employer's link can be found. */
		posting: string;
	} = $props();

	const id = $props.id();
</script>

<div class="max-w-xl space-y-1.5">
	<div class="flex flex-wrap items-center justify-between gap-x-3">
		<label for={id} class="text-sm font-medium">Employer's application link</label>
		<a
			href={posting}
			target="_blank"
			rel="noopener noreferrer"
			class="flex min-h-11 items-center gap-1.5 text-sm font-semibold text-primary hover:underline"
		>
			Find it in the posting <ExternalLink size={14} aria-hidden="true" />
		</a>
	</div>
	<input
		{id}
		type="url"
		inputmode="url"
		autocomplete="off"
		maxlength="2048"
		placeholder="https://"
		data-link={matchId}
		bind:value
		aria-invalid={problem ? 'true' : undefined}
		aria-describedby={problem ? `${id}-problem` : undefined}
		class="field"
	/>
	{#if problem}
		<p id="{id}-problem" role="alert" class="text-sm text-amber-600 dark:text-amber-400">{problem}</p>
	{/if}
</div>
