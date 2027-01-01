<script lang="ts">
	import type { Snippet } from 'svelte';

	interface Props {
		title: string;
		/** One short line under the title. */
		sub?: string;
		/** The buttons of the page. */
		children?: Snippet;
	}
	let { title, sub, children }: Props = $props();
</script>

<header class="flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
	<div class="min-w-0">
		<h1 class="text-[30px] font-bold leading-[1.1] tracking-[-0.03em] [overflow-wrap:anywhere] md:text-[34px]">
			{title}
		</h1>
		{#if sub}<p class="mt-1 text-sm text-muted-foreground">{sub}</p>{/if}
	</div>
	{#if children}<div class="flex flex-wrap items-center gap-2.5">{@render children()}</div>{/if}
</header>
