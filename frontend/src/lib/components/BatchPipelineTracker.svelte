<script lang="ts">
	import { messages } from '$lib/stores/websocket';
	import { Card, Chip, Progress } from '$lib/components/ui';

	type StepStatus = 'waiting' | 'active' | 'done' | 'error';

	interface PipelineStep {
		id: string;
		label: string;
		progressRange: [number, number]; // [start, end)
	}

	const steps: PipelineStep[] = [
		{ id: 'scrape', label: 'Scanning Sources', progressRange: [0, 0.35] },
		{ id: 'rank', label: 'Ranking & Filtering', progressRange: [0.35, 0.55] },
		{ id: 'store', label: 'Storing Matches', progressRange: [0.55, 0.58] },
		{ id: 'fit', label: 'Fit Analysis', progressRange: [0.58, 0.65] },
		{ id: 'cv', label: 'CV Generation', progressRange: [0.65, 1.0] },
	];

	// Extract latest status message
	const latestStatus = $derived.by(() => {
		const msgs = $messages;
		for (let i = msgs.length - 1; i >= 0; i--) {
			if (msgs[i]?.type === 'status') return msgs[i];
		}
		return null;
	});

	const progress = $derived(latestStatus?.progress ?? 0);
	const statusMessage = $derived(latestStatus?.message ?? 'Initializing...');
	const isError = $derived(progress < 0);
	const isComplete = $derived(progress >= 1.0);

	function getStepStatus(step: PipelineStep): StepStatus {
		if (isError) {
			// Mark the active step as error, everything after as waiting
			const activeIdx = steps.findIndex(s => progress >= 0 ?
				(progress >= s.progressRange[0] && progress < s.progressRange[1]) : false);
			const idx = steps.indexOf(step);
			if (idx < activeIdx) return 'done';
			if (idx === activeIdx) return 'error';
			return 'waiting';
		}
		if (isComplete) return 'done';
		if (progress >= step.progressRange[1]) return 'done';
		if (progress >= step.progressRange[0]) return 'active';
		return 'waiting';
	}

	// Calculate sub-progress within the active step (0-1)
	function getStepProgress(step: PipelineStep): number {
		const status = getStepStatus(step);
		if (status === 'done') return 1;
		if (status === 'waiting' || status === 'error') return 0;
		const [start, end] = step.progressRange;
		const range = end - start;
		if (range <= 0) return 0;
		return Math.min(1, Math.max(0, (progress - start) / range));
	}

	// Time tracking
	let startTime = $state(Date.now());
	let elapsed = $state(0);
	let intervalId: ReturnType<typeof setInterval>;

	$effect(() => {
		startTime = Date.now();
		intervalId = setInterval(() => {
			elapsed = Math.floor((Date.now() - startTime) / 1000);
		}, 1000);
		return () => clearInterval(intervalId);
	});

	function formatElapsed(s: number): string {
		const m = Math.floor(s / 60);
		const sec = s % 60;
		return m > 0 ? `${m}m ${sec.toString().padStart(2, '0')}s` : `${sec}s`;
	}
</script>

<Card title={isComplete ? 'Search complete' : isError ? 'Search failed' : 'Search in progress'}>
	{#snippet actions()}
		<span class="text-sm tabular-nums text-muted-foreground">{formatElapsed(elapsed)}</span>
	{/snippet}
	{#if !isError && !isComplete}
		<Progress label="Overall" value={progress} max={1} />
	{/if}
	<ol class="space-y-2">
		{#each steps as step (step.id)}
			{@const status = getStepStatus(step)}
			<li class="space-y-2">
				<div class="flex min-h-8 items-center justify-between gap-3">
					<span class="text-sm {status === 'waiting' ? 'text-muted-foreground' : 'font-medium'}">
						{step.label}
					</span>
					{#if status === 'done'}<Chip tone="good">Done</Chip>
					{:else if status === 'error'}<Chip tone="bad">Failed</Chip>
					{:else if status === 'active'}<Chip tone="info">{Math.round(getStepProgress(step) * 100)}%</Chip>
					{/if}
				</div>
				{#if status === 'active' || status === 'error'}
					<p class="text-xs [overflow-wrap:anywhere] {status === 'error' ? 'text-red-600 dark:text-red-400' : 'text-muted-foreground'}">
						{statusMessage}
					</p>
				{/if}
			</li>
		{/each}
	</ol>
	{#if isError && !steps.some((step) => getStepStatus(step) === 'error')}
		<p class="text-sm text-red-600 dark:text-red-400 [overflow-wrap:anywhere]">{statusMessage}</p>
	{:else if isComplete}
		<p class="text-sm [overflow-wrap:anywhere]">{statusMessage}</p>
	{/if}
</Card>
