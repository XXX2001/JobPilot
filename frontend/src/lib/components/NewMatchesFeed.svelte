<script lang="ts">
	import type { MatchBrief } from '$lib/types/today';
	import { Button, Card, Chip, Fold, Row, Rows } from '$lib/components/ui';

	interface Props {
		highConfidence: MatchBrief[];
		worthReviewing: MatchBrief[];
		skipped: MatchBrief[];
		total: number;
		since: string;
		/** A fact about the whole list, under the heading. */
		sub?: string;
	}

	let { highConfidence, worthReviewing, skipped, total, since, sub }: Props = $props();

	/** A group shows this many; the rest is folded. */
	const SHOWN = 5;

	function sinceLabel(iso: string): string {
		if (!iso) return 'the last 24 h';
		const dt = new Date(iso);
		const now = new Date();
		const diffMs = now.getTime() - dt.getTime();
		const diffH = Math.floor(diffMs / 3_600_000);
		if (diffH < 1) return 'the last hour';
		if (diffH < 24) return `the last ${diffH} h`;
		const diffD = Math.floor(diffH / 24);
		return `the last ${diffD} day${diffD !== 1 ? 's' : ''}`;
	}

	const tone = (score: number) => (score >= 80 ? 'good' : score >= 60 ? 'warn' : 'bad');
</script>

{#snippet jobs(list: MatchBrief[])}
	<Rows>
		{#each list as m (m.id)}
			<Row href="/queue" title={m.job_title ?? 'Job without a title'} sub={m.company ?? undefined}>
				{#snippet side()}<Chip tone={tone(m.score)}>{Math.round(m.score)}%</Chip>{/snippet}
			</Row>
		{/each}
	</Rows>
{/snippet}

{#snippet group(name: string, list: MatchBrief[])}
	{#if list.length}
		<div class="flex min-w-0 flex-col gap-1">
			<h3 class="text-sm font-semibold text-muted-foreground">{name} ({list.length})</h3>
			{@render jobs(list.slice(0, SHOWN))}
			{#if list.length > SHOWN}
				<Fold label="More" count={list.length - SHOWN}>{@render jobs(list.slice(SHOWN))}</Fold>
			{/if}
		</div>
	{/if}
{/snippet}

<Card title="What's new" {sub}>
	{#snippet actions()}<Button kind="quiet" href="/queue">All jobs</Button>{/snippet}
	{#if total === 0}
		<p class="text-sm text-muted-foreground">
			No new matches in {sinceLabel(since)}. Press "Scan for Jobs" on the Jobs page to search now.
		</p>
	{:else}
		<p class="text-xs text-muted-foreground">{total} in {sinceLabel(since)}</p>
		{@render group('Apply first', highConfidence)}
		{@render group('Worth a look', worthReviewing)}
		{#if skipped.length > 0}
			<Fold label="Probably not" count={skipped.length}>{@render jobs(skipped)}</Fold>
		{/if}
	{/if}
</Card>
