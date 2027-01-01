<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { dailyLimit } from '$lib/stores/dailyLimit';
	import type { Application, QueueMatch } from '$lib/types/api';
	import type { AutopilotStatus, PrepareQueue } from '$lib/types/assist';
	import type { TodayResponse } from '$lib/types/today';
	import { LEVELS, pickHint, stateText } from '$lib/utils/autopilot';
	import { groupRequests, localTime } from '$lib/utils/prepare';
	import { newToday, sentToday, waitingForOwner } from '$lib/utils/todayLoop';

	/** The loop of the day: new jobs, sent, waiting for the owner, automation. What cannot be read is left out. */
	let { today }: { today: TodayResponse | null } = $props();

	interface Search {
		plan?: { waiting: number; next_at: string | null } | null;
	}
	let search = $state<Search | null>(null);
	let list = $state<{ matches: QueueMatch[]; total: number } | null>(null);
	let applications = $state<Application[] | null>(null);
	let queue = $state<PrepareQueue | null>(null);
	let autopilot = $state<AutopilotStatus | null>(null);
	let loaded = $state(false);

	export async function load() {
		const read = <T,>(path: string) => apiFetch<T>(path).catch(() => null);
		[search, list, applications, queue, autopilot] = await Promise.all([
			read<Search>('/api/queue/status'),
			read<{ matches: QueueMatch[]; total: number }>('/api/queue'),
			read<{ applications: Application[] }>('/api/applications?limit=200').then((r) => r?.applications ?? null),
			read<PrepareQueue>('/api/prepare'),
			read<AutopilotStatus>('/api/autopilot')
		]);
		loaded = true;
	}
	onMount(load);

	const added = $derived(newToday(list?.matches ?? []));
	const sent = $derived($dailyLimit && applications ? sentToday(applications, $dailyLimit.resets_at) : 0);
	const full = $derived(
		!!$dailyLimit && Math.max(sent, $dailyLimit.used) >= $dailyLimit.limit || queue?.pause?.reason === 'daily_limit'
	);
	const waiting = $derived(waitingForOwner(queue?.requests ?? [], today?.blocked_actions.actions ?? []));
	const working = $derived(groupRequests(queue?.requests ?? []).working);
	/** Why no queued form starts now. A form that is being filled is no reason to worry. */
	const pause = $derived(queue?.pause && queue.pause.reason !== 'filling' ? queue.pause : null);
	const level = $derived(LEVELS.find(([name]) => name === autopilot?.stage)?.[1]);
	const forms = (count: number) => `${count} ${count === 1 ? 'form' : 'forms'}`;
</script>

<section aria-label="The loop today" class="mb-6 grid grid-cols-2 gap-3 md:grid-cols-4 md:gap-4">
	{#if list}
		<a href="/queue" class="bg-card hover:bg-accent rounded-2xl p-5 transition-colors">
			<h2 class="text-muted-foreground text-xs font-medium">New today</h2>
			<p class="mt-2 text-3xl font-semibold tabular-nums tracking-tight">{added}</p>
			<p class="mt-1 text-sm">{added === 1 ? 'job' : 'jobs'} added to your list of {list.total}</p>
			{#if search?.plan?.waiting && search.plan.next_at}
				<p class="text-muted-foreground mt-2 text-xs">Next look at {localTime(search.plan.next_at)}</p>
			{/if}
		</a>
	{/if}

	{#if $dailyLimit && applications}
		<a href="/tracker" class="bg-card hover:bg-accent rounded-2xl p-5 transition-colors">
			<h2 class="text-muted-foreground text-xs font-medium">Sent today</h2>
			<p class="mt-2 text-3xl font-semibold tabular-nums tracking-tight">
				{sent}{' '}<span class="text-muted-foreground text-lg font-medium">of {$dailyLimit.limit}</span>
			</p>
			<p class="mt-1 text-sm">
				{full ? 'the daily limit is reached' : sent === 1 ? 'application sent' : 'applications sent'}
			</p>
			<p class="text-muted-foreground mt-2 text-xs">Starts again: {localTime($dailyLimit.resets_at)}</p>
		</a>
	{/if}

	{#if loaded && (today || queue)}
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
				<p class="mt-3 text-sm">{today && queue ? 'Nothing waits for you.' : 'The whole list could not be read.'}</p>
			{/if}
			{#if working.length}
				<p class="text-muted-foreground mt-2 text-xs">
					{#if working[0].status === 'filling'}
						JobPilot fills a form now{#if working.length > 1}, {working.length - 1} more in line{/if}.
					{:else}
						{forms(working.length)} in line to be filled.
						{#if pause}
							<span class="text-amber-500">
								{pause.message}{#if pause.until}{' '}Next form: {localTime(pause.until)}.{/if}
							</span>
						{/if}
					{/if}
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
