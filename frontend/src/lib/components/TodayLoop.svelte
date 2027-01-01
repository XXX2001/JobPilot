<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { dailyLimit } from '$lib/stores/dailyLimit';
	import type { Application, QueueMatch } from '$lib/types/api';
	import type { AutopilotStatus, PrepareQueue, PrepareRequest } from '$lib/types/assist';
	import type { TodayResponse } from '$lib/types/today';
	import { LEVELS, pickHint, stateText } from '$lib/utils/autopilot';
	import { groupRequests, localTime, reasonText, serverDate } from '$lib/utils/prepare';
	import { dayStart, newToday, sentRows, waitingForOwner } from '$lib/utils/todayLoop';
	import NewMatchesFeed from '$lib/components/NewMatchesFeed.svelte';
	import { Button, Card, Chip, Fold, Lead, Loading, Progress, Row, Rows } from '$lib/components/ui';

	/** The day in one sentence, then the jobs behind it. What cannot be read is left out. */
	let { today, children }: { today: TodayResponse | null; children?: Snippet } = $props();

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

	const sent = $derived($dailyLimit && applications ? sentRows(applications, $dailyLimit.resets_at) : null);
	const full = $derived(
		!!$dailyLimit && Math.max(sent?.length ?? 0, $dailyLimit.used) >= $dailyLimit.limit || queue?.pause?.reason === 'daily_limit'
	);
	const groups = $derived(groupRequests(queue?.requests ?? []));
	const working = $derived(groups.working);
	/** Forms that stopped in the day of the limit. */
	const notSent = $derived.by((): PrepareRequest[] => {
		if (!$dailyLimit) return [];
		const start = dayStart($dailyLimit.resets_at);
		return [...groups.ended, ...groups.failed].filter(
			(row) =>
				row.finished_at &&
				serverDate(row.finished_at).getTime() >= start &&
				!sent?.some((done) => done.id === row.application_id)
		);
	});
	const open = $derived(waitingForOwner(queue?.requests ?? [], today?.blocked_actions.actions ?? []));
	const openCount = $derived(open.reduce((sum, item) => sum + item.count, 0));
	/** Why no queued form starts now. A form that is being filled is no reason to worry. */
	const pause = $derived(queue?.pause && queue.pause.reason !== 'filling' ? queue.pause : null);
	const level = $derived(LEVELS.find(([name]) => name === autopilot?.stage)?.[1]);

	/** A list shows this many; the rest is folded. */
	const SHOWN = 5;
	const forms = (count: number) => `${count} ${count === 1 ? 'form' : 'forms'}`;
	const named = (row: { title: string; company: string }) => `${row.title}, ${row.company}`;

	const headline = $derived.by(() => {
		if (!sent || !$dailyLimit) return 'What JobPilot sent today could not be read.';
		const stopped = notSent.length ? ` and stopped ${forms(notSent.length)}` : '';
		return `JobPilot sent ${sent.length} of ${$dailyLimit.limit} applications today${stopped}.`;
	});

	/** What comes next, and what holds it back. */
	const next = $derived.by(() => {
		const parts: string[] = [];
		const first = working[0];
		if (first?.status === 'filling') {
			parts.push(`Filling now: ${named(first)}.`);
		} else if (full && $dailyLimit) {
			parts.push(`The daily limit is reached. Starts again: ${localTime($dailyLimit.resets_at)}.`);
		} else if (pause && working.length) {
			parts.push(`${pause.message}${pause.until ? ` Next form: ${localTime(pause.until)}.` : ''}`);
		} else if (first) {
			parts.push(`Next: ${named(first)}.`);
		} else if (search?.plan?.waiting && search.plan.next_at) {
			parts.push(`Next search at ${localTime(search.plan.next_at)}.`);
		}
		// The usual state of Send is said by the level button alone.
		if (autopilot && (autopilot.stage !== 'send' || autopilot.paused || autopilot.opens_at)) parts.push(stateText(autopilot));
		if (autopilot && pickHint(autopilot)) parts.push(pickHint(autopilot));
		return parts.join(' ');
	});

	const subline = $derived.by(() => {
		if (!list) return undefined;
		const added = newToday(list.matches);
		const look = search?.plan?.waiting && search.plan.next_at ? ` Next look at ${localTime(search.plan.next_at)}.` : '';
		return `${added} ${added === 1 ? 'job' : 'jobs'} added today to your list of ${list.total}.${look}`;
	});
</script>

{#snippet levelButton()}
	{#if autopilot}
		<Button href="/settings?tab=autopilot" aria-label={level ? `Automation: ${level}. Change the level` : 'Change the level'}>
			{level ? `Automation: ${level}` : 'Change the level'}
		</Button>
	{/if}
{/snippet}

{#if !loaded}
	<Loading label="Loading today" rows={2} />
{:else}
	<section aria-label="The loop today" class="flex min-w-0 flex-col gap-3">
		<Lead then={next} actions={levelButton}>{headline}</Lead>
		{#if sent && $dailyLimit}
			<a href="/tracker" aria-label="Sent today: open applications" class="flex min-h-11 items-center rounded-[14px]">
				<Progress label="Sent today" value={sent.length} max={$dailyLimit.limit} />
			</a>
		{/if}
	</section>
{/if}

{@render children?.()}

{#if sent?.length}
	<Card title="Sent today">
		{#snippet actions()}<Button kind="quiet" href="/tracker">All applications</Button>{/snippet}
		<Rows>
			{#each sent as row (row.id)}
				<Row
					href="/tracker"
					title={row.job_title ?? 'Job without a title'}
					sub={row.company ?? undefined}
					side={row.applied_at ? localTime(row.applied_at) : undefined}
				/>
			{/each}
		</Rows>
	</Card>
{/if}

{#snippet stopped(list: PrepareRequest[])}
	<Rows>
		{#each list as row (row.id)}
			{@const why = reasonText(row)}
			<Row title={row.title} sub={row.company}>
				{#snippet side()}
					{#if row.application_status === 'needs_verification'}<Chip tone="warn">Not confirmed</Chip>{:else}<Chip tone="bad">Not sent</Chip>{/if}
				{/snippet}
				<p class="max-w-[72ch] text-sm [overflow-wrap:anywhere]">{why.text || 'No reason was recorded.'}</p>
				{#if why.details}
					<Fold label="Details"><p class="max-w-[72ch] text-muted-foreground">{why.details}</p></Fold>
				{/if}
			</Row>
		{/each}
	</Rows>
{/snippet}

{#if notSent.length}
	<Card title="Stopped today">
		{@render stopped(notSent.slice(0, SHOWN))}
		{#if notSent.length > SHOWN}
			<Fold label="More" count={notSent.length - SHOWN}>{@render stopped(notSent.slice(SHOWN))}</Fold>
		{/if}
	</Card>
{/if}

{#if working.length}
	<Card title="Next in line">
		{#snippet actions()}<Button kind="quiet" href="/queue">Open Jobs</Button>{/snippet}
		<Rows>
			{#each working.slice(0, SHOWN) as row (row.id)}
				<Row href="/queue" title={row.title} sub={row.company}>
					{#snippet side()}
						{#if row.status === 'filling'}<Chip tone="good">Filling now</Chip>{/if}
					{/snippet}
				</Row>
			{/each}
		</Rows>
		{#if working.length > SHOWN}<p class="text-xs text-muted-foreground">{working.length - SHOWN} more in line.</p>{/if}
	</Card>
{/if}

{#if openCount}
	<Fold label="Open forms" count={openCount}>
		<Rows>
			{#each open as item (item.text)}
				<Row href={item.href} title={`${item.count} ${item.text}`} />
			{/each}
		</Rows>
	</Fold>
{:else if loaded && !(today && queue)}
	<p class="text-xs text-muted-foreground">The list of open forms could not be read.</p>
{/if}

{#if today}
	<NewMatchesFeed
		highConfidence={today.new_matches.high_confidence}
		worthReviewing={today.new_matches.worth_reviewing}
		skipped={today.new_matches.skipped}
		total={today.new_matches.total}
		since={today.new_matches.since}
		sub={subline}
	/>
{/if}
