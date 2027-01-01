<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLButtonAttributes } from 'svelte/elements';

	interface Props extends Omit<HTMLButtonAttributes, 'class' | 'children'> {
		tone?: 'plain' | 'good' | 'warn' | 'bad' | 'info';
		/** With a value the chip is a choice to press, as a filter. */
		pressed?: boolean;
		children: Snippet;
	}
	let { tone = 'plain', pressed, children, ...rest }: Props = $props();

	const tones = {
		plain: 'bg-press text-foreground/80',
		good: 'bg-green-500/15 text-green-400',
		warn: 'bg-amber-500/15 text-amber-400',
		bad: 'bg-red-500/15 text-red-400',
		info: 'bg-blue-500/15 text-blue-400'
	};
</script>

{#if pressed === undefined}
	<span
		class="inline-flex min-h-[26px] flex-none items-center gap-1.5 rounded-pill px-2.5 py-0.5 text-[13px] font-semibold leading-tight {tones[tone]}"
	>
		{@render children()}
	</span>
{:else}
	<button
		type="button"
		aria-pressed={pressed}
		class="inline-flex min-h-11 items-center gap-1.5 rounded-pill px-4 text-sm font-semibold transition-colors disabled:opacity-50 {pressed
			? 'bg-foreground text-background'
			: 'bg-press text-foreground/80 hover:bg-muted'}"
		{...rest}
	>
		{@render children()}
	</button>
{/if}
