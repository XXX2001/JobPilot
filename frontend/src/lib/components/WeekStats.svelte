<script lang="ts">
	import type { WeekStatsSection } from '$lib/types/today';
	import { Button, Card } from '$lib/components/ui';

	let { stats }: { stats: WeekStatsSection } = $props();

	const sent = $derived(stats.applications_submitted);
	/** The server sends a figure, or a dash when only the Gmail connection could tell. */
	const rate = $derived(/^\d/.test(stats.response_rate) ? stats.response_rate.split(' ')[0] : '');
</script>

<!-- The count of the day against its limit is the sentence on top of Today. -->
<Card title="This week">
	{#snippet actions()}<Button kind="quiet" href="/analytics">Statistics</Button>{/snippet}
	<p class="text-sm">
		{sent} {sent === 1 ? 'application' : 'applications'} sent in the last 7 days.{rate ? ` Response rate: ${rate}.` : ''}
	</p>
</Card>
