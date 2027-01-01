<script lang="ts">
	import type { Snippet } from 'svelte';
	import { X } from 'lucide-svelte';
	import { focusTrap } from '$lib/utils/focusTrap';
	import Button from './Button.svelte';

	interface Props {
		title: string;
		/** Escape, the ground behind and the cross. Without it only the buttons close the dialog. */
		onclose?: () => void;
		wide?: boolean;
		children: Snippet;
		/** The buttons, always in view. */
		foot?: Snippet;
	}
	let { title, onclose, wide = false, children, foot }: Props = $props();
	const id = $props.id();

	function onkeydown(event: KeyboardEvent) {
		if (!onclose || event.key !== 'Escape' || event.defaultPrevented) return;
		event.preventDefault();
		onclose();
	}
</script>

<!-- Render it inside {#if}: it takes the focus when it comes and gives it back when it goes. -->
<div
	role="dialog"
	aria-modal="true"
	aria-labelledby={id}
	tabindex="-1"
	{onkeydown}
	use:focusTrap
	class="fixed inset-0 z-50 flex items-end justify-center bg-black/60 outline-none md:items-center md:p-6"
>
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div class="absolute inset-0" onclick={() => onclose?.()}></div>
	<div
		class="relative flex max-h-[88dvh] w-full flex-col rounded-t-card bg-card shadow-2xl md:rounded-card {wide
			? 'md:max-w-4xl'
			: 'md:max-w-lg'}"
	>
		<div class="flex items-center justify-between gap-4 py-4 pl-6 pr-4">
			<h2 {id} class="min-w-0 text-xl font-semibold [overflow-wrap:anywhere]">{title}</h2>
			{#if onclose}<Button icon={X} aria-label="Close" onclick={onclose} />{/if}
		</div>
		<div class="min-h-0 flex-1 overflow-y-auto px-6 pb-6">{@render children()}</div>
		{#if foot}<div class="flex flex-wrap items-center gap-2.5 px-6 pb-6 pt-1">{@render foot()}</div>{/if}
	</div>
</div>
