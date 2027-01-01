<script lang="ts">
	import type { Snippet } from 'svelte';
	import { X } from 'lucide-svelte';

	interface Props {
		kind?: 'info' | 'good' | 'warn' | 'bad';
		onclose?: () => void;
		children: Snippet;
	}
	let { kind = 'info', onclose, children }: Props = $props();

	const kinds = {
		info: 'bg-card text-foreground',
		good: 'bg-green-500/15 text-green-400',
		warn: 'bg-amber-500/15 text-amber-400',
		bad: 'bg-red-500/15 text-red-400'
	};
</script>

<div
	role={kind === 'bad' ? 'alert' : 'status'}
	class="flex min-h-12 items-center gap-2 rounded-[18px] pl-[18px] pr-1 text-sm {kinds[kind]}"
>
	<div class="min-w-0 flex-1 py-3 [overflow-wrap:anywhere]">{@render children()}</div>
	{#if onclose}
		<button
			type="button"
			onclick={onclose}
			aria-label="Dismiss"
			class="grid h-11 w-11 flex-none place-items-center rounded-full"
		>
			<X size={17} aria-hidden="true" />
		</button>
	{/if}
</div>
