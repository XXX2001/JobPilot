<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		/** The sentence that says what matters now. */
		children: Snippet;
		/** What comes next, quieter, on the line below. */
		then?: string;
		actions?: Snippet;
	}
	let { children, then, actions }: Props = $props();
</script>

<div class="flex flex-wrap items-center justify-between gap-x-5 gap-y-3">
	<div class="min-w-0 flex-[1_1_280px]">
		<p class="text-xl font-semibold leading-[1.3] tracking-[-0.015em] [overflow-wrap:anywhere] md:text-[22px]">
			{@render children()}
		</p>
		{#if then}<p class="mt-1 text-sm text-muted-foreground">{then}</p>{/if}
	</div>
	{#if actions}<div class="flex flex-wrap items-center gap-2.5">{@render actions()}</div>{/if}
</div>
