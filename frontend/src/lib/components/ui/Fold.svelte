<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLDetailsAttributes } from 'svelte/elements';
	import { ChevronRight } from 'lucide-svelte';

	interface Props extends Omit<HTMLDetailsAttributes, 'class' | 'children' | 'open'> {
		label?: string;
		count?: number;
		open?: boolean;
		children: Snippet;
	}
	let { label = 'Details', count, open = $bindable(false), children, ...rest }: Props = $props();
</script>

<details bind:open class="min-w-0" {...rest}>
	<summary
		class="inline-flex min-h-11 cursor-pointer list-none items-center gap-1.5 rounded-[14px] pr-2 text-sm text-muted-foreground transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden"
	>
		<ChevronRight size={16} aria-hidden="true" class="flex-none transition-transform [details[open]>summary>&]:rotate-90" />
		<span>{label}{#if count !== undefined}&nbsp;<span class="tabular-nums">({count})</span>{/if}</span>
	</summary>
	<div class="min-w-0 pb-1 pt-1.5 text-sm [overflow-wrap:anywhere]">{@render children()}</div>
</details>
