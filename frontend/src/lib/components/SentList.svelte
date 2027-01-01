<script lang="ts">
	import type { Application } from '$lib/types/api';
	import SentButtons from './SentButtons.svelte';
	import StepTrace from './StepTrace.svelte';
	import {
		dateTime,
		maybeSent,
		proofText,
		replyOf,
		sentCounts,
		sentRows,
		webLink
	} from '$lib/utils/sentList';
	import { needsUserAction } from '$lib/utils/trackerColumns';

	/** What was sent to employers, and what may have been. */
	let {
		applications,
		onresolved,
		onboard
	}: {
		applications: Application[];
		onresolved: (application: Application) => void;
		/** Opens the board, which holds the rest. */
		onboard: () => void;
	} = $props();

	const sent = $derived(sentRows(applications));
	const maybe = $derived(maybeSent(applications));
	const unsent = $derived(
		applications.filter((app) => needsUserAction(app.status) && app.status !== 'needs_verification')
	);
	const counts = $derived(sentCounts(applications));
	const tiles = $derived([
		['Sent today', counts.today],
		['Last 7 days', counts.week],
		['Sent in all', counts.all],
		['Replies', counts.replies]
	]);

	const eventName = (type: string) =>
		type.charAt(0).toUpperCase() + type.slice(1).replaceAll('_', ' ');
	/** An event often repeats the note or the proof that stand above it. */
	const eventText = (app: Application, text?: string) =>
		!text || (app.notes && text.startsWith(app.notes)) || text === app.confirmation_evidence
			? ''
			: text;
</script>

{#snippet job(app: Application)}
	{@const link = webLink(app.url)}
	<div class="min-w-0">
		{#if link}
			<a
				href={link}
				target="_blank"
				rel="noopener noreferrer"
				class="break-words text-sm font-medium hover:text-primary hover:underline"
				>{app.job_title ?? 'Unknown position'}</a
			>
		{:else}
			<p class="break-words text-sm font-medium">{app.job_title ?? 'Unknown position'}</p>
		{/if}
		<p class="break-words text-xs text-muted-foreground">
			{[app.company, app.location].filter(Boolean).join(' · ') || 'Company not recorded'}
		</p>
	</div>
{/snippet}

{#snippet details(app: Application)}
	{#if app.notes || app.cv_note || app.accepted_terms?.length || app.request_id || app.events?.length}
		<details class="mt-2 text-xs">
			<summary class="w-fit cursor-pointer text-muted-foreground hover:text-foreground">
				Details<span class="sr-only"> of {app.job_title ?? 'this application'}</span>
			</summary>
			<div class="mt-2 space-y-2">
				{#if app.notes}
					{#if app.confirmation_source === 'user'}
						<p class="text-muted-foreground">JobPilot's note from before you confirmed:</p>
					{/if}
					<p class="whitespace-pre-wrap break-words">{app.notes}</p>
				{/if}
				{#if app.cv_note}<p class="break-words">CV: {app.cv_note}</p>{/if}
				{#if app.accepted_terms?.length}
					<p class="break-words">Accepted for you: {app.accepted_terms.join('; ')}</p>
				{/if}
				{#if app.request_id}<StepTrace requestId={app.request_id} steps={app.steps} />{/if}
				{#if app.events?.length}
					<ul class="space-y-0.5 text-muted-foreground">
						{#each app.events as event (event.id)}
							{@const text = eventText(app, event.details)}
							<li class="break-words">
								{dateTime(event.event_date)} · {eventName(event.event_type)}{#if text}: {text}{/if}
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</details>
	{/if}
{/snippet}

<dl class="mb-4 grid max-w-3xl grid-cols-2 gap-2 sm:grid-cols-4">
	{#each tiles as [label, count] (label)}
		<div class="rounded-lg border border-border bg-card px-4 py-2">
			<dt class="text-xs text-muted-foreground">{label}</dt>
			<dd class="text-xl font-semibold tabular-nums">{count}</dd>
		</div>
	{/each}
</dl>
{#if maybe.length}
	<p class="mb-3 text-xs">
		<a href="#maybe-sent" class="text-amber-600 underline dark:text-amber-400"
			>Maybe sent: {maybe.length}</a
		>
	</p>
{/if}

{#if unsent.length}
	<p class="mb-3 text-xs text-muted-foreground">
		{unsent.length} prepared and not recorded as sent:
		<button type="button" onclick={onboard} class="underline hover:text-foreground"
			>see All Applications</button
		>
	</p>
{/if}

<section aria-label="Sent" class="max-w-5xl">
	{#if !sent.length}
		<p class="text-sm text-muted-foreground">No application is recorded as sent.</p>
	{:else}
		<ul class="divide-y divide-border rounded-lg border border-border bg-card">
			{#each sent as app (app.id)}
				{@const reply = replyOf(app)}
				<li class="px-4 py-3" data-application={app.id}>
					<div class="grid gap-x-4 gap-y-1 md:grid-cols-[9rem_minmax(0,2fr)_minmax(0,2fr)_minmax(0,1fr)]">
						<p class="text-xs tabular-nums text-muted-foreground">
							<span class="sr-only">Sent: </span>{app.applied_at
								? dateTime(app.applied_at)
								: 'Date not recorded'}
						</p>
						{@render job(app)}
						<p class="break-words text-xs">
							<span class="mr-1 text-muted-foreground">Proof:</span>{proofText(app)}
						</p>
						<p class="break-words text-xs">
							{#if reply}
								<span class="font-medium">{reply.text}</span>
								{#if reply.date}<span class="block text-muted-foreground">{dateTime(reply.date)}</span>{/if}
							{:else}
								<span class="text-muted-foreground">No reply yet</span>
							{/if}
						</p>
					</div>
					{@render details(app)}
				</li>
			{/each}
		</ul>
	{/if}
</section>

{#if maybe.length}
	<section id="maybe-sent" aria-labelledby="maybe-sent-title" class="mt-6 max-w-5xl">
		<h2 id="maybe-sent-title" class="text-sm font-semibold tracking-tight">
			Maybe sent ({maybe.length})
		</h2>
		<p class="mb-2 mt-0.5 text-xs text-muted-foreground">
			JobPilot does not know whether these arrived, and does not apply to these jobs again. Look on
			the employer's site or in your mail, then say which it was.
		</p>
		<ul class="divide-y divide-border rounded-lg border border-border bg-card">
			{#each maybe as app (app.id)}
				<li class="px-4 py-3" data-application={app.id}>
					<div class="flex flex-wrap items-start justify-between gap-x-4 gap-y-2">
						<div class="min-w-0">
							{@render job(app)}
							<p class="text-xs text-muted-foreground">Tried {dateTime(app.created_at)}</p>
						</div>
						<SentButtons
							applicationId={app.id}
							job={app.job_title ?? 'this application'}
							onresolved={(_, application) => onresolved(application)}
						/>
					</div>
					{@render details(app)}
				</li>
			{/each}
		</ul>
	</section>
{/if}
