<script lang="ts">
	interface Props {
		/** The name for a screen reader. */
		label: string;
		value: number;
		max?: number;
	}
	let { label, value, max = 1 }: Props = $props();
	const part = $derived(max > 0 ? Math.min(Math.max(value / max, 0), 1) * 100 : 0);
</script>

<div
	role="progressbar"
	aria-label={label}
	aria-valuemin={0}
	aria-valuemax={100}
	aria-valuenow={Math.round(part)}
	class="h-2 w-full overflow-hidden rounded bg-foreground/10"
>
	<div class="h-full rounded bg-primary transition-all duration-300" style="width: {part}%"></div>
</div>
