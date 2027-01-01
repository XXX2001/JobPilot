<script lang="ts">
	let { score }: { score: number } = $props();

	const tone = $derived(
		score >= 80 ? 'text-green-500' : score >= 60 ? 'text-yellow-500' : 'text-red-500'
	);
	const radius = 18;
	const circumference = 2 * Math.PI * radius;
	const offset = $derived(circumference - (score / 100) * circumference);
</script>

<div class="relative inline-flex h-12 w-12 flex-none items-center justify-center">
	<svg class="absolute top-0 left-0" width="48" height="48" viewBox="0 0 48 48">
		<circle cx="24" cy="24" r={radius} fill="none" stroke="currentColor"
			class="text-muted" stroke-width="3" />
		<circle cx="24" cy="24" r={radius} fill="none" stroke="currentColor" class={tone}
			stroke-width="3" stroke-dasharray={circumference}
			stroke-dashoffset={offset} stroke-linecap="round"
			transform="rotate(-90 24 24)" />
	</svg>
	<span class="text-sm font-semibold tabular-nums {tone}">{score}</span>
</div>
