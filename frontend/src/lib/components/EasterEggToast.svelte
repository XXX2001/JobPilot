<script lang="ts">
	import { onMount } from 'svelte';
	import { Button } from '$lib/components/ui';
	import { X } from 'lucide-svelte';

	let {
		message,
		duration = 5000,
		onclose
	}: {
		message: string;
		/** Accepted from older callers and not shown. */
		emoji?: string;
		type?: 'milestone' | 'info' | 'celebration';
		duration?: number;
		onclose?: () => void;
	} = $props();

	let visible = $state(true);
	let exiting = $state(false);

	function dismiss() {
		exiting = true;
		setTimeout(() => {
			visible = false;
			onclose?.();
		}, 300);
	}

	onMount(() => {
		const timer = setTimeout(dismiss, duration);
		return () => clearTimeout(timer);
	});
</script>

{#if visible}
	<div
		class="fixed inset-x-4 top-4 z-[100] flex items-center gap-2 rounded-[18px] bg-popover py-1 pl-[18px] pr-1 shadow-xl md:left-auto md:w-[380px] {exiting
			? 'animate-fade-out-down'
			: ''}"
		role="status"
	>
		<p class="min-w-0 flex-1 text-sm font-medium [overflow-wrap:anywhere]">{message}</p>
		<Button kind="quiet" icon={X} aria-label="Dismiss" onclick={dismiss} />
	</div>
{/if}
