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

<div class="space-y-1.5">
	<div class="flex flex-wrap items-baseline justify-between gap-x-3">
		<label for={id} class="text-xs font-medium">Employer's application link</label>
		<a
			href={posting}
			target="_blank"
			rel="noopener noreferrer"
			class="text-primary flex items-center gap-1 text-xs hover:underline"
		>
			Find it in the posting <ExternalLink size={11} />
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
		class="border-border bg-background focus:border-primary/50 w-full rounded-md border px-2.5 py-1.5 text-sm focus:outline-none"
	/>
	{#if problem}
		<p id="{id}-problem" role="alert" class="text-xs text-amber-600 dark:text-amber-400">{problem}</p>
	{/if}
</div>
