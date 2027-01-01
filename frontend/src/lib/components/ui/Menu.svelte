<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Ellipsis } from 'lucide-svelte';
	import Button from './Button.svelte';

	interface Props {
		/** What the three dots hold, for a screen reader. */
		label?: string;
		/** Buttons and links with class="menuitem". A press on one closes the menu. */
		children: Snippet;
	}
	let { label = 'More', children }: Props = $props();

	const id = $props.id();
	let open = $state(false);
	let box = $state<HTMLElement | null>(null);
	let button = $state<HTMLElement | null>(null);

	/** The panel lines up with the side of the button that has room for it. */
	let left = $state(false);
	function toggle() {
		left = (button?.getBoundingClientRect().right ?? 0) < 260;
		open = !open;
	}
	function outside(event: Event) {
		if (open && event.target instanceof Node && !box?.contains(event.target)) open = false;
	}
	function onkeydown(event: KeyboardEvent) {
		if (!open || event.key !== 'Escape') return;
		event.preventDefault();
		open = false;
		button?.focus();
	}
	function pressed(event: MouseEvent) {
		if (event.target instanceof Element && event.target.closest('.menuitem')) open = false;
	}
</script>

<svelte:window onpointerdown={outside} onfocusin={outside} />

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div bind:this={box} class="relative flex-none" {onkeydown}>
	<Button
		bind:el={button}
		icon={Ellipsis}
		aria-label={label}
		aria-expanded={open}
		aria-controls={id}
		onclick={toggle}
	/>
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<div
		{id}
		hidden={!open}
		onclick={pressed}
		class="absolute top-full z-30 mt-1.5 min-w-[200px] max-w-[calc(100vw-32px)] rounded-[18px] bg-popover p-1.5 shadow-xl {left
			? 'left-0'
			: 'right-0'}"
	>
		{@render children()}
	</div>
</div>
