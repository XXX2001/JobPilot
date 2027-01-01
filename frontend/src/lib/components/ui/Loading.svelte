<script lang="ts">
	interface Props {
		label?: string;
		/** How many rows are likely to come. */
		rows?: number;
	}
	let { label = 'Loading', rows = 3 }: Props = $props();
</script>

<div role="status" aria-label={label} class="flex flex-col gap-2">
	{#each { length: rows } as _, i (i)}
		<div class="h-12 animate-pulse rounded-[14px] bg-muted/60"></div>
	{/each}
</div>
