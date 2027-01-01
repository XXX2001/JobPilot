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

	let bar = $state<HTMLElement | null>(null);
	let width = $state(0);
	/** More tabs follow at this side: the edge fades. */
	let before = $state(false);
	let after = $state(false);
	function edges() {
		if (!bar) return;
		before = bar.scrollLeft > 4;
		after = bar.scrollWidth - bar.clientWidth - bar.scrollLeft > 4;
	}
	// The open tab is in view, and only the bar moves for it.
	$effect(() => {
		void [current, width, items];
		const tab = bar?.querySelector<HTMLElement>('[aria-current]');
		if (bar && tab) {
			const over = tab.offsetLeft + tab.offsetWidth + 28 - (bar.scrollLeft + bar.clientWidth);
			const under = bar.scrollLeft - (tab.offsetLeft - 28);
			if (over > 0) bar.scrollLeft += over;
			else if (under > 0) bar.scrollLeft -= under;
		}
		edges();
	});
	const fade = $derived(
		before || after
			? `mask-image: linear-gradient(to right, ${before ? 'transparent, #000 32px' : '#000 0'}, ${after ? '#000 calc(100% - 32px), transparent' : '#000 100%'})`
			: undefined
	);

	const look = (on: boolean) =>
		`inline-flex min-h-11 flex-none items-center gap-2 whitespace-nowrap rounded-[19px] px-3 text-sm font-semibold transition-colors focus-visible:-outline-offset-2 md:px-[18px] ${
			on ? 'bg-accent text-foreground' : 'text-muted-foreground hover:text-foreground'
		}`;
</script>

{#snippet words(item: Item)}
	{item.label}
	{#if item.count}<span class="text-[13px] tabular-nums text-muted-foreground">{item.count}</span>{/if}
{/snippet}

<nav
	bind:this={bar}
	bind:clientWidth={width}
	onscroll={edges}
	style={fade}
	aria-label={label}
	class="relative flex w-fit max-w-full gap-0.5 overflow-x-auto rounded-pill bg-card p-[3px] [scrollbar-width:none]"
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
