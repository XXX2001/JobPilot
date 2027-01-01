<script lang="ts">
	import type { Snippet } from 'svelte';
	import type { HTMLAnchorAttributes, HTMLButtonAttributes } from 'svelte/elements';
	import { LoaderCircle } from 'lucide-svelte';
	import { cn } from '$lib/utils';
	import type { IconPart } from './types';

	interface Props
		extends Omit<HTMLButtonAttributes, 'class' | 'children'>,
			Pick<HTMLAnchorAttributes, 'href' | 'target' | 'rel' | 'download'> {
		/** primary: the one action of the page. quiet: green words, no ground. danger: takes something away. */
		kind?: 'plain' | 'primary' | 'quiet' | 'danger';
		icon?: IconPart;
		/** The work of this button goes on: a turning sign, and no second press. */
		busy?: boolean;
		class?: string;
		children?: Snippet;
		el?: HTMLElement | null;
	}
	let {
		kind = 'plain',
		icon: Icon,
		busy = false,
		disabled = false,
		href,
		type = 'button',
		class: className,
		children,
		el = $bindable(null),
		...rest
	}: Props = $props();

	const looks = {
		plain: 'bg-press px-5 text-foreground hover:bg-muted',
		primary: 'bg-primary px-5 text-primary-foreground hover:bg-primary/90',
		quiet: 'px-3 text-primary hover:bg-press',
		danger: 'bg-press px-5 text-red-400 hover:bg-muted'
	};
</script>

<svelte:element
	this={href ? 'a' : 'button'}
	bind:this={el}
	{href}
	type={href ? undefined : type}
	disabled={href ? undefined : disabled || busy}
	aria-busy={busy || undefined}
	class={cn(
		'inline-flex min-h-11 items-center justify-center gap-2 whitespace-nowrap rounded-pill text-sm font-semibold transition-colors disabled:cursor-default disabled:opacity-50',
		looks[kind],
		// Only a sign: a round button. Its aria-label says what it does.
		!children && 'w-11 px-0',
		className
	)}
	{...rest}
>
	{#if busy}
		<LoaderCircle size={17} class="flex-none animate-spin" aria-hidden="true" />
	{:else if Icon}
		<Icon size={17} class="flex-none" aria-hidden="true" />
	{/if}
	{@render children?.()}
</svelte:element>
