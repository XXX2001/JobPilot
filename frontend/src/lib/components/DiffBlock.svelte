<script lang="ts">
	import { wordDiff, type DiffSpan } from '$lib/utils/wordDiff';

	interface Props {
		section: string;
		originalText: string;
		editedText: string;
		reason: string;
	}

	let { section, originalText, editedText, reason }: Props = $props();

	let spans: DiffSpan[] = $derived(wordDiff(originalText, editedText));
</script>

<div class="min-w-0 rounded-[14px] bg-press px-4 py-3">
	<p class="text-sm font-semibold">{section}</p>
	{#if reason}
		<p class="mt-0.5 text-xs text-muted-foreground">{reason}</p>
	{/if}

	<!-- Inline word-level diff -->
	<div class="mt-2 text-sm leading-relaxed [overflow-wrap:anywhere]">
		{#each spans as span}
			{#if span.type === 'removed'}
				<del class="rounded bg-red-500/20 text-red-400">{span.text}</del>
			{:else if span.type === 'added'}
				<ins class="rounded bg-green-500/20 text-green-400 no-underline">{span.text}</ins>
			{:else}
				<span>{span.text}</span>
			{/if}
			{' '}
		{/each}
	</div>
</div>
