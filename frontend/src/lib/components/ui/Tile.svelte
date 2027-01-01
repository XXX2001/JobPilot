<script lang="ts">
	interface Props {
		label: string;
		value: string | number;
		/** Quieter, beside the number: "of 10". */
		of?: string;
		note?: string;
		/** With an address the tile is a link. */
		href?: string;
	}
	let { label, value, of, note, href }: Props = $props();
</script>

<svelte:element
	this={href ? 'a' : 'div'}
	{href}
	class="flex min-w-0 flex-col gap-1 rounded-card bg-card px-[18px] py-5 md:px-6 {href
		? 'transition-colors hover:bg-accent'
		: ''}"
>
	<span class="text-xs font-medium text-muted-foreground">{label}</span>
	<span class="text-[30px] font-semibold leading-tight tracking-[-0.03em] tabular-nums md:text-[34px]">
		{value}{#if of}<span class="ml-1.5 text-base font-normal tracking-normal text-muted-foreground">{of}</span>{/if}
	</span>
	{#if note}<span class="text-xs text-muted-foreground">{note}</span>{/if}
</svelte:element>
