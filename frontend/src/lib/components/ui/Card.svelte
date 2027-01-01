<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn } from '$lib/utils';

	interface Props extends Omit<HTMLAttributes<HTMLElement>, 'title' | 'class'> {
		/** The heading, which also names the section. */
		title?: string;
		sub?: string;
		/** Chips or buttons at the right of the heading. */
		actions?: Snippet;
		children?: Snippet;
		class?: string;
	}
	let { title, sub, actions, children, class: className, ...rest }: Props = $props();
	const id = $props.id();
</script>

<section
	aria-labelledby={title ? id : undefined}
	class={cn('flex min-w-0 flex-col gap-3.5 rounded-card bg-card px-[18px] py-5 md:px-6 md:py-[26px]', className)}
	{...rest}
>
	{#if title || actions}
		<div class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
			<div class="min-w-0">
				{#if title}<h2 {id} class="text-[17px] font-semibold leading-snug">{title}</h2>{/if}
				{#if sub}<p class="mt-0.5 text-xs text-muted-foreground">{sub}</p>{/if}
			</div>
			{#if actions}<div class="flex flex-wrap items-center gap-2">{@render actions()}</div>{/if}
		</div>
	{/if}
	{@render children?.()}
</section>
