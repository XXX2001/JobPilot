<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLLiAttributes } from 'svelte/elements';
	import { ChevronRight } from 'lucide-svelte';
	import { cn } from '$lib/utils';

	interface Props extends Omit<HTMLLiAttributes, 'title' | 'class' | 'children' | 'onclick'> {
		title: string;
		/** The quiet line under the title. */
		sub?: string | Snippet;
		/** At the right of the row: a date, a chip, a number. */
		side?: string | Snippet;
		/** Left of the words, part of what is pressed: an icon or a time. */
		lead?: Snippet;
		/** Left of the row and apart from it: a checkbox. */
		before?: Snippet;
		/** Buttons of the row, apart from it. */
		actions?: Snippet;
		/** The detail. With it, a press on the row opens and closes it. */
		children?: Snippet;
		open?: boolean;
		/** Without a detail: the row is a link, or a button. */
		href?: string;
		onclick?: () => void;
		/** The row whose detail stands elsewhere on the page. */
		current?: boolean;
		class?: string;
	}
	let {
		title,
		sub,
		side,
		lead,
		before,
		actions,
		children,
		open = $bindable(false),
		href,
		onclick,
		current = false,
		class: className,
		...rest
	}: Props = $props();

	const id = $props.id();
	// The detail is made on the first opening and then kept, with what was typed in it.
	let made = $state(false);
	$effect.pre(() => {
		if (open) made = true;
	});

	const press =
		'flex min-h-12 min-w-0 flex-[1_1_220px] items-center gap-3 rounded-[14px] px-2.5 py-2 text-left';
	const live = `${press} transition-colors hover:bg-accent aria-[current=true]:bg-accent`;
</script>

{#snippet say(part: string | Snippet)}
	{#if typeof part === 'string'}{part}{:else}{@render part()}{/if}
{/snippet}

{#snippet words()}
	{#if lead}<span class="flex flex-none items-center text-muted-foreground">{@render lead()}</span>{/if}
	<span class="flex min-w-0 flex-1 flex-col gap-0.5 [overflow-wrap:anywhere]">
		<span class="text-sm font-medium leading-snug">{title}</span>
		{#if sub}<span class="text-xs text-muted-foreground">{@render say(sub)}</span>{/if}
	</span>
	{#if side}
		<span class="flex max-w-[45%] flex-none flex-wrap items-center justify-end gap-2 text-right text-xs tabular-nums text-muted-foreground">
			{@render say(side)}
		</span>
	{/if}
{/snippet}

<li class={cn('min-w-0', className)} {...rest}>
	<div class="flex flex-wrap items-center gap-x-2">
		{#if before}<div class="flex min-h-11 flex-none items-center pl-2.5">{@render before()}</div>{/if}
		{#if children}
			<button
				type="button"
				aria-expanded={open}
				aria-controls={made ? id : undefined}
				onclick={() => {
					open = !open;
					onclick?.();
				}}
				class={live}
			>
				{@render words()}
				<ChevronRight
					size={17}
					aria-hidden="true"
					class="flex-none text-muted-foreground transition-transform {open ? 'rotate-90' : ''}"
				/>
			</button>
		{:else if href}
			<a {href} {onclick} aria-current={current || undefined} class={live}>{@render words()}</a>
		{:else if onclick}
			<button type="button" {onclick} aria-current={current || undefined} class={live}>
				{@render words()}
			</button>
		{:else}
			<div class={press}>{@render words()}</div>
		{/if}
		{#if actions}
			<div class="flex flex-none flex-wrap items-center gap-1.5 pl-2.5 pr-1.5 md:pl-0">{@render actions()}</div>
		{/if}
	</div>
	{#if children && made}
		<div {id} hidden={!open} class="px-2.5 pb-4 pt-1.5">{@render children()}</div>
	{/if}
</li>
