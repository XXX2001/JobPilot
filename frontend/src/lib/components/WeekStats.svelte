<script lang="ts">
	import type { WeekStatsSection } from '$lib/types/today';
	import { Tile } from '$lib/components/ui';

	interface Props {
		stats: WeekStatsSection;
	}

	let { stats }: Props = $props();
	const id = $props.id();

	/** The server sends a figure, or a dash with the reason in brackets. */
	const [, rate, note] = $derived(stats.response_rate.match(/^(\S+)\s*\(?(.*?)\)?$/) ?? ['', stats.response_rate, '']);
</script>

<!-- The count of the day against its limit is the sentence on top of Today. -->
<section aria-labelledby={id} class="flex min-w-0 flex-col gap-3">
	<h2 {id} class="text-[17px] font-semibold">This week</h2>
	<div class="grid grid-cols-2 gap-3 md:gap-5">
		<Tile label="Submitted" value={stats.applications_submitted} note="last 7 days" />
		<Tile label="Response rate" value={rate} note={note || undefined} />
	</div>
</section>
