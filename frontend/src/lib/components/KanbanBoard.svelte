<script lang="ts">
	import { createEventDispatcher } from 'svelte';
	import { Button, Card, Chip, Fold, Menu, Row, Rows } from '$lib/components/ui';
	import { dateTime, webLink } from '$lib/utils/sentList';
	import { serverDate } from '$lib/utils/prepare';
	import type { Application } from '$lib/types/api';
	import SentButtons from './SentButtons.svelte';
	import { columnFor, needsUserAction, stateOf, statusForColumn } from '$lib/utils/trackerColumns';

	/** In the order of the page. The two folded ones hold what did not go out. */
	const COLUMNS: { id: string; label: string; heading?: string; folded?: boolean }[] = [
		{ id: 'applied', label: 'Applied' },
		{ id: 'heard_back', label: 'Heard Back' },
		{ id: 'interview', label: 'Interview' },
		{ id: 'offer', label: 'Offer' },
		{ id: 'rejected', label: 'Rejected' },
		{ id: 'to_submit', label: 'To submit', heading: 'Not recorded as sent', folded: true },
		{ id: 'not_submitted', label: 'Not submitted', folded: true }
	];

	let { applications = [] }: { applications: Application[] } = $props();

	const dispatch = createEventDispatcher<{
		update: { id: number; status: string };
		addEvent: { id: number; event_type: string; details?: string };
		resolved: { application: Application };
	}>();

	let draggedId = $state<number | null>(null);
	let dragOverCol = $state<string | null>(null);
	let noteInputs = $state<Record<number, string>>({});

	const byColumn = $derived(() => {
		const map: Record<string, Application[]> = {};
		for (const col of COLUMNS) map[col.id] = [];
		for (const app of applications) {
			map[columnFor(stateOf(app))].push(app);
		}
		return map;
	});

	function onDragStart(e: DragEvent, id: number) {
		draggedId = id;
		if (e.dataTransfer) {
			e.dataTransfer.effectAllowed = 'move';
		}
	}

	function onDragOver(e: DragEvent, col: string) {
		e.preventDefault();
		dragOverCol = col;
	}

	function onDrop(e: DragEvent, col: string) {
		e.preventDefault();
		if (draggedId !== null && col !== getColForApp(draggedId)) {
			dispatch('update', { id: draggedId, status: statusForColumn(col) });
		}
		draggedId = null;
		dragOverCol = null;
	}

	function onDragEnd() {
		draggedId = null;
		dragOverCol = null;
	}

	function getColForApp(id: number): string {
		const app = applications.find((a) => a.id === id);
		if (!app) return 'to_submit';
		return columnFor(stateOf(app));
	}

	function addNote(appId: number) {
		const note = (noteInputs[appId] ?? '').trim();
		if (!note) return;
		dispatch('addEvent', { id: appId, event_type: 'note', details: note });
		noteInputs = { ...noteInputs, [appId]: '' };
	}

	function addEvent(appId: number, eventType: string) {
		dispatch('addEvent', { id: appId, event_type: eventType });
	}

	const shortDate = (iso: string) =>
		serverDate(iso).toLocaleDateString([], { day: 'numeric', month: 'short' });
</script>

{#snippet rows(items: Application[])}
	<Rows>
		{#each items as app (app.id)}
			{@const title = app.job_title ?? 'Unknown Position'}
			{@const link = webLink(app.url)}
			<Row
				{title}
				sub={app.company ?? '—'}
				draggable="true"
				ondragstart={(e: DragEvent) => onDragStart(e, app.id)}
				ondragend={onDragEnd}
				class="cursor-grab active:cursor-grabbing {draggedId === app.id ? 'opacity-40' : ''}"
				data-application={app.id}
			>
				{#snippet side()}
					{#if app.status === 'needs_verification'}
						<span title={app.confirmation_evidence ?? ''}><Chip tone="warn">unverified</Chip></span>
					{:else if app.status === 'awaiting_submission'}
						<Chip>prepared</Chip>
					{/if}
					<span>{shortDate(app.applied_at ?? app.created_at)}</span>
				{/snippet}
				<div class="space-y-3">
					<p class="text-xs text-muted-foreground">
						{app.applied_at ? 'Sent' : 'Prepared'}
						{dateTime(app.applied_at ?? app.created_at)} · <span class="capitalize">{app.method}</span>
					</p>
					{#if needsUserAction(app.status)}
						<div class="[&_button]:min-h-11 [&_button]:text-sm">
							<SentButtons
								applicationId={app.id}
								job={app.job_title ?? 'this application'}
								onresolved={(_, application) => dispatch('resolved', { application })}
							/>
						</div>
					{/if}
					{#if (app.events?.length ?? 0) > 0}
						<ul class="max-w-[72ch] space-y-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">
							{#each (app.events ?? []).slice(-2) as evt (evt.id)}
								<li class="line-clamp-2">
									<span class="capitalize">{evt.event_type.replace('_', ' ')}</span>
									{#if evt.details} · {evt.details}{/if}
								</li>
							{/each}
						</ul>
					{/if}
					<div class="flex max-w-lg items-center gap-2">
						<input
							type="text"
							placeholder="Add note…"
							value={noteInputs[app.id] ?? ''}
							oninput={(e) => {
								noteInputs = { ...noteInputs, [app.id]: (e.target as HTMLInputElement).value };
							}}
							onkeydown={(e) => e.key === 'Enter' && addNote(app.id)}
							class="field min-w-0 flex-1"
						/>
						<Menu label="Add event">
							{#each [['heard_back', 'Heard Back'], ['interview', 'Interview'], ['offer', 'Offer'], ['rejected', 'Rejection']] as [et, label] (et)}
								<button type="button" class="menuitem" onclick={() => addEvent(app.id, et)}>{label}</button>
							{/each}
						</Menu>
					</div>
					<div class="flex flex-col items-start">
						{#if app.job_match_id || link}
							<a
								href={app.job_match_id ? `/jobs/${app.job_match_id}` : link}
								target={app.job_match_id ? undefined : '_blank'}
								rel={app.job_match_id ? undefined : 'noopener noreferrer'}
								class="inline-flex min-h-11 items-center text-sm font-semibold text-primary hover:underline"
								>Job page<span class="sr-only">: {title}</span></a
							>
						{/if}
						{#if app.accepted_terms?.length || (app.method === 'auto' && app.notes)}
							<Fold label="What JobPilot did">
								<div class="max-w-[72ch] space-y-2">
									{#if app.accepted_terms?.length}
										<p>Accepted for you: {app.accepted_terms.join('; ')}</p>
									{/if}
									{#if app.method === 'auto' && app.notes}
										<p class="whitespace-pre-wrap text-muted-foreground">{app.notes}</p>
									{/if}
								</div>
							</Fold>
						{/if}
					</div>
				</div>
			</Row>
		{/each}
	</Rows>
{/snippet}

<div class="flex min-w-0 flex-col gap-5">
	{#each COLUMNS.filter((c) => !c.folded && byColumn()[c.id].length) as col (col.id)}
		<Card
			role="region"
			aria-label="{col.label} column"
			aria-labelledby={undefined}
			ondragover={(e: DragEvent) => onDragOver(e, col.id)}
			ondrop={(e: DragEvent) => onDrop(e, col.id)}
			class={dragOverCol === col.id ? 'bg-accent' : ''}
		>
			<h2 class="flex items-baseline gap-2 text-[17px] font-semibold leading-snug">
				{col.label}
				<span class="text-xs font-normal tabular-nums text-muted-foreground">
					{byColumn()[col.id].length}
				</span>
			</h2>
			{@render rows(byColumn()[col.id])}
		</Card>
	{/each}

	{#if COLUMNS.some((c) => !byColumn()[c.id].length)}
		<!-- The empty columns: one quiet card, and each line takes a dropped application. -->
		<Card class="gap-0 py-2 md:py-2.5">
			{#each COLUMNS.filter((c) => !byColumn()[c.id].length) as col (col.id)}
				<div
					role="region"
					aria-label="{col.label} column"
					ondragover={(e) => onDragOver(e, col.id)}
					ondrop={(e) => onDrop(e, col.id)}
					class="-mx-2.5 flex min-h-11 items-center justify-between gap-3 rounded-[14px] px-2.5 text-sm text-muted-foreground {dragOverCol ===
					col.id
						? 'bg-accent'
						: ''}"
				>
					<span>{col.heading ?? col.label}</span>
					<span class="text-xs">{draggedId === null ? 'None' : 'Drop here'}</span>
				</div>
			{/each}
		</Card>
	{/if}

	{#each COLUMNS.filter((c) => c.folded && byColumn()[c.id].length) as col (col.id)}
		<Card
			role="region"
			aria-label="{col.label} column"
			aria-labelledby={undefined}
			ondragover={(e: DragEvent) => onDragOver(e, col.id)}
			ondrop={(e: DragEvent) => onDrop(e, col.id)}
			class="py-2 md:py-2.5 {dragOverCol === col.id ? 'bg-accent' : ''}"
		>
			<Fold label={col.heading ?? col.label} count={byColumn()[col.id].length}>
				{@render rows(byColumn()[col.id])}
			</Fold>
		</Card>
	{/each}
</div>
