<script lang="ts" generics="T extends string">
	import type { HTMLAnchorAttributes } from 'svelte/elements';

	interface Item {
		id: T;
		label: string;
		/** With an address the tab is a link. */
		href?: string;
		count?: number;
	}
	interface Props {
		/** The name of the group for a screen reader. */
		label: string;
		items: readonly Item[];
		current: T | undefined;
		/** A press on any tab, also on the open one. */
		onpick?: (id: T) => void;
		/** More attributes for each link, as data-sveltekit-noscroll. */
		link?: HTMLAnchorAttributes;
	}
	let { label, items, current, onpick, link }: Props = $props();

	const look = (on: boolean) =>
		`inline-flex min-h-11 flex-none items-center gap-2 whitespace-nowrap rounded-[19px] px-4 text-sm font-semibold transition-colors focus-visible:-outline-offset-2 md:px-[18px] ${
			on ? 'bg-accent text-foreground' : 'text-muted-foreground hover:text-foreground'
		}`;
</script>

{#snippet words(item: Item)}
	{item.label}
	{#if item.count}<span class="text-[13px] tabular-nums text-muted-foreground">{item.count}</span>{/if}
{/snippet}

<nav
	aria-label={label}
	class="flex w-fit max-w-full gap-0.5 overflow-x-auto rounded-pill bg-card p-[3px] [scrollbar-width:none]"
>
	{#each items as item (item.id)}
		{@const on = item.id === current}
		{#if item.href}
			<a
				{...link}
				href={item.href}
				aria-current={on ? 'page' : undefined}
				onclick={() => onpick?.(item.id)}
				class={look(on)}>{@render words(item)}</a
			>
		{:else}
			<button
				type="button"
				aria-current={on ? 'page' : undefined}
				onclick={() => onpick?.(item.id)}
				class={look(on)}>{@render words(item)}</button
			>
		{/if}
	{/each}
</nav>
