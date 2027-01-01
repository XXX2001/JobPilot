<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import SetupWizard from '$lib/components/SetupWizard.svelte';
	import { Button, Card, Empty, Loading, Notice, PageHead, Tile } from '$lib/components/ui';
	import { shortDate } from '$lib/utils/dates';
	import { errorText } from '$lib/utils/formModel';
	import type { SetupStatus } from '$lib/types/api';

	interface Summary {
		total_apps: number;
		apps_this_week: number;
		response_rate: number;
		avg_match_score?: number;
	}

	interface DailyTrend {
		date: string;
		count: number;
	}

	interface TrendsResponse {
		trends: DailyTrend[];
		days: number;
	}

	let summary = $state<Summary | null>(null);
	let trends = $state<DailyTrend[]>([]);
	let setupStatus = $state<SetupStatus | null>(null);
	let showWizard = $state(false);
	let loading = $state(true);
	let error = $state('');

	async function load() {
		loading = true;
		error = '';
		try {
			const [s, t, status] = await Promise.all([
				apiFetch<Summary>('/api/analytics/summary'),
				apiFetch<TrendsResponse>('/api/analytics/trends?days=30'),
				apiFetch<SetupStatus>('/api/settings/status')
			]);
			summary = s;
			trends = t.trends ?? [];
			setupStatus = status;
			showWizard = !status.setup_complete;
		} catch (e) {
			error = errorText(e);
		} finally {
			loading = false;
		}
	}

	const maxCount = $derived(Math.max(...trends.map((t) => t.count), 1));

	/** Noon: a day keeps its name in every time zone. */
	const dayName = (date: string) => shortDate(`${date}T12:00:00Z`);

	onMount(load);
</script>

{#if showWizard && setupStatus}
	<SetupWizard
		status={setupStatus}
		on:close={() => (showWizard = false)}
		on:complete={() => { showWizard = false; load(); }}
	/>
{/if}

<div class="page">
	<PageHead title="Statistics">
		{#if setupStatus && !setupStatus.setup_complete}
			<Button onclick={() => (showWizard = true)}>Complete Setup</Button>
		{/if}
	</PageHead>

	{#if error}
		<Notice kind="bad">
			<div class="flex flex-wrap items-center gap-3">
				<p class="min-w-0 flex-1">The statistics could not be read. {error}</p>
				<Button kind="quiet" onclick={load}>Try again</Button>
			</div>
		</Notice>
	{/if}

	{#if loading}
		<Loading label="Loading statistics" rows={4} />
	{:else if !error}
		{#if summary}
			<div class="grid grid-cols-2 gap-3 md:gap-5 lg:grid-cols-4">
				<Tile label="Sent in all" value={summary.total_apps} />
				<Tile label="Sent in the last 7 days" value={summary.apps_this_week} />
				<Tile
					label="Response rate"
					value={`${summary.response_rate}%`}
					note="Interview, offer or rejection"
				/>
				<Tile
					label="Average match score"
					value={summary.avg_match_score != null ? `${summary.avg_match_score}%` : '—'}
					note="All jobs found"
				/>
			</div>
		{/if}

		<Card title="Applications per day" sub="Last 30 days">
			{#if trends.every((t) => t.count === 0)}
				<Empty title="No data yet" />
			{:else}
				<div role="img" aria-label="Applications per day bar chart" class="min-w-0">
					<div class="flex h-44 items-end gap-px border-b border-foreground/15 sm:gap-1">
						{#each trends as day (day.date)}
							<div
								class="flex h-full min-w-0 flex-1 flex-col items-center justify-end gap-1"
								title="{dayName(day.date)}: {day.count}"
							>
								{#if day.count > 0}
									<span class="text-[13px] tabular-nums text-muted-foreground">{day.count}</span>
									<div
										class="w-full max-w-8 rounded-t bg-primary"
										style="height: {(day.count / maxCount) * 85}%"
									></div>
								{/if}
							</div>
						{/each}
					</div>
					<div class="mt-1.5 flex justify-between text-[13px] text-muted-foreground">
						<span>{dayName(trends[0].date)}</span>
						<span>{dayName(trends[Math.floor(trends.length / 2)].date)}</span>
						<span>{dayName(trends[trends.length - 1].date)}</span>
					</div>
				</div>
			{/if}
		</Card>
	{/if}
</div>
