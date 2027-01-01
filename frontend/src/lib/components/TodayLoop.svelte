<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { dailyLimit } from '$lib/stores/dailyLimit';
	import type { AutopilotStatus, PrepareQueue } from '$lib/types/assist';
	import type { TodayResponse } from '$lib/types/today';
	import { LEVELS, pickHint, stateText } from '$lib/utils/autopilot';
	import { groupRequests, localTime } from '$lib/utils/prepare';
	import { waitingForOwner } from '$lib/utils/todayLoop';

	/** The loop of the day: found, sent, waiting for the owner, automation. What cannot be read is left out. */
	let { today }: { today: TodayResponse | null } = $props();

	interface Search {
		running: boolean;
		plan?: { waiting: number; found: number; new: number; next_at: string | null } | null;
	}
	let search = $state<Search | null>(null);
	let queue = $state<PrepareQueue | null>(null);
	let autopilot = $state<AutopilotStatus | null>(null);
	let loaded = $state(false);

	export async function load() {
		const read = <T,>(path: string) => apiFetch<T>(path).catch(() => null);
		[search, queue, autopilot] = await Promise.all([
			read<Search>('/api/queue/status'),
			read<PrepareQueue>('/api/prepare'),
			read<AutopilotStatus>('/api/autopilot')
		]);
		loaded = true;
	}
	onMount(load);

	const plan = $derived(search?.plan?.found ? search.plan : null);
	const fresh = $derived(today?.new_matches.total ?? 0);
	const waiting = $derived(waitingForOwner(queue?.requests ?? [], today?.blocked_actions.actions ?? []));
	const working = $derived(groupRequests(queue?.requests ?? []).working.length);
	const level = $derived(LEVELS.find(([name]) => name === autopilot?.stage)?.[1]);
	const jobs = (count: number) => `${count} ${count === 1 ? 'job' : 'jobs'}`;
</script>

<section aria-label="The loop today" class="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4 md:gap-4">
	{#if today}
		<a href="/queue" class="bg-card hover:bg-accent rounded-2xl p-5 transition-colors">
			<h2 class="text-muted-foreground text-xs font-medium">Found</h2>
			<p class="mt-2 text-3xl font-semibold tabular-nums tracking-tight">{plan ? plan.new : fresh}</p>
			<p class="mt-1 text-sm">
				{#if plan}
					new {plan.new === 1 ? 'job' : 'jobs'} in the last search, of {plan.found} seen
				{:else}
					new {fresh === 1 ? 'job' : 'jobs'} since your last visit
				{/if}
			</p>
			{#if search?.running}
				<p class="text-muted-foreground mt-2 text-xs">Searching now</p>
			{:else if search?.plan?.waiting && search.plan.next_at}
				<p class="text-muted-foreground mt-2 text-xs">Next look at {localTime(search.plan.next_at)}</p>
			{:else if plan && fresh}
				<p class="text-muted-foreground mt-2 text-xs">{jobs(fresh)} since your last visit</p>
			{/if}
		</a>
	{/if}

	{#if $dailyLimit}
		<a href="/tracker" class="bg-card hover:bg-accent rounded-2xl p-5 transition-colors">
			<h2 class="text-muted-foreground text-xs font-medium">Sent today</h2>
			<p class="mt-2 text-3xl font-semibold tabular-nums tracking-tight">
				{$dailyLimit.used}{' '}<span class="text-muted-foreground text-lg font-medium">of {$dailyLimit.limit}</span>
			</p>
			<p class="mt-1 text-sm">
				{$dailyLimit.used >= $dailyLimit.limit ? 'the daily limit is reached' : 'sent or possibly sent'}
			</p>
			<p class="text-muted-foreground mt-2 text-xs">Starts again: {localTime($dailyLimit.resets_at)}</p>
		</a>
	{/if}

	{#if today && loaded}
		<div class="bg-card col-span-2 rounded-2xl p-5">
			<h2 class="text-muted-foreground text-xs font-medium">Waiting for you</h2>
			{#if waiting.length}
				<ul class="-mx-2 mt-1">
					{#each waiting as item (item.text)}
						<li>
							<a href={item.href} class="hover:bg-accent flex items-baseline gap-3 rounded-lg px-2 py-1.5 text-sm transition-colors">
								<span class="min-w-6 text-right text-lg font-semibold tabular-nums text-amber-500">{item.count}</span>
								<span class="min-w-0 flex-1">{item.text}</span>
								<span aria-hidden="true" class="text-muted-foreground">→</span>
							</a>
						</li>
					{/each}
				</ul>
			{:else}
				<p class="mt-3 text-sm">{queue ? 'Nothing waits for you.' : 'The list of forms could not be read.'}</p>
			{/if}
			{#if working}
				<p class="text-muted-foreground mt-2 text-xs">
					JobPilot works on {working} more {working === 1 ? 'form' : 'forms'}.
				</p>
			{/if}
		</div>
	{/if}

	{#if autopilot}
		<div class="bg-card col-span-2 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-2xl px-5 py-4 md:col-span-4">
			<h2 class="text-muted-foreground text-xs font-medium">Automation</h2>
			{#if level}<span class="bg-accent rounded-full px-3 py-1 text-xs font-semibold">{level}</span>{/if}
			<p class="min-w-0 basis-full text-sm sm:flex-1 sm:basis-0">
				{stateText(autopilot)}
				{#if pickHint(autopilot)}<span class="text-amber-500">{pickHint(autopilot)}</span>{/if}
			</p>
			<a href="/settings?tab=autopilot" class="text-primary text-sm font-medium hover:underline">Change the level</a>
		</div>
	{/if}
</section>
