<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		/** What is so, in one sentence. */
		title: string;
		/** When or how that changes. */
		text?: string;
		/** At most one button. */
		children?: Snippet;
	}
	let { title, text, children }: Props = $props();
</script>

<div class="flex flex-col items-start gap-1 py-1">
	<p class="text-base">{title}</p>
	{#if text}<p class="text-sm text-muted-foreground">{text}</p>{/if}
	{#if children}<div class="mt-3">{@render children()}</div>{/if}
</div>
