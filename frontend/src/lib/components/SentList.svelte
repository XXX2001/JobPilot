<script lang="ts">
	import { ChevronRight } from 'lucide-svelte';
	import type { Application } from '$lib/types/api';
	import { Button, Card, Chip, Empty, Fold, Row, Rows } from '$lib/components/ui';
	import SentButtons from './SentButtons.svelte';
	import StepTrace from './StepTrace.svelte';
	import {
		dateTime,
		maybeSent,
		proofText,
		replyOf,
		sentRows,
		webLink,
		type Reply
	} from '$lib/utils/sentList';
	import { serverDate } from '$lib/utils/prepare';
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
	let maybeOpen = $state(false);

	const shortDate = (iso: string) =>
		serverDate(iso).toLocaleDateString([], { day: 'numeric', month: 'short' });
	const who = (app: Application) =>
		[app.company, app.location].filter(Boolean).join(' · ') || 'Company not recorded';
	/** A chip has room for a state, not for the sentence about a mail. */
	const chipText = (reply: Reply) => (reply.text.length > 12 ? 'Reply' : reply.text);
	const chipTone = (reply: Reply) =>
		reply.text === 'Rejected' ? 'bad' : ['Interview', 'Offer'].includes(reply.text) ? 'good' : 'info';

	const eventName = (type: string) =>
		type.charAt(0).toUpperCase() + type.slice(1).replaceAll('_', ' ');
	/** An event often repeats the note or the proof that stand above it. */
	const eventText = (app: Application, text?: string) =>
		!text || (app.notes && text.startsWith(app.notes)) || text === app.confirmation_evidence
			? ''
			: text;
</script>

{#snippet posting(app: Application)}
	{@const link = webLink(app.url)}
	{#if link}
		<a
			href={link}
			target="_blank"
			rel="noopener noreferrer"
			class="inline-flex min-h-11 items-center text-sm font-semibold text-primary hover:underline"
			>Job page<span class="sr-only">: {app.job_title ?? 'Unknown position'}</span></a
		>
	{/if}
{/snippet}

{#snippet details(app: Application, withProof: boolean)}
	{@const more = app.notes || app.cv_note || app.accepted_terms?.length || app.request_id || app.events?.length}
	{#if withProof || more}
		<details class="min-w-0">
			<summary
				class="inline-flex min-h-11 cursor-pointer list-none items-center gap-1.5 rounded-[14px] pr-2 text-sm text-muted-foreground hover:text-foreground [&::-webkit-details-marker]:hidden"
			>
				<ChevronRight size={16} aria-hidden="true" class="flex-none transition-transform [details[open]>summary>&]:rotate-90" />
				<span>Details<span class="sr-only">&nbsp;of {app.job_title ?? 'this application'}</span></span>
			</summary>
			<div class="max-w-[72ch] space-y-2 pb-1 pt-1.5 text-sm [overflow-wrap:anywhere]">
				{#if withProof}<p><span class="text-muted-foreground">Proof:</span> {proofText(app)}</p>{/if}
				{#if app.notes}
					{#if app.confirmation_source === 'user'}
						<p class="text-muted-foreground">JobPilot's note from before you confirmed:</p>
					{/if}
					<p class="whitespace-pre-wrap">{app.notes}</p>
				{/if}
				{#if app.cv_note}<p>CV: {app.cv_note}</p>{/if}
				{#if app.accepted_terms?.length}
					<p>Accepted for you: {app.accepted_terms.join('; ')}</p>
				{/if}
				{#if app.request_id}
					<div class="[&_summary]:flex [&_summary]:min-h-11 [&_summary]:items-center">
						<StepTrace requestId={app.request_id} steps={app.steps} />
					</div>
				{/if}
				{#if app.events?.length}
					<ul class="space-y-0.5 text-muted-foreground">
						{#each app.events as event (event.id)}
							{@const text = eventText(app, event.details)}
							<li>
								{dateTime(event.event_date)} · {eventName(event.event_type)}{#if text}: {text}{/if}
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</details>
	{/if}
{/snippet}

<Card title="Sent">
	{#snippet actions()}
		{#if maybe.length}
			<Button kind="quiet" href="#maybe-sent" onclick={() => (maybeOpen = true)}>Maybe sent</Button>
		{/if}
	{/snippet}
	{#if !sent.length}
		<Empty title="No application is recorded as sent." />
	{:else}
		<Rows>
			{#each sent as app (app.id)}
				{@const reply = replyOf(app)}
				<Row title={app.job_title ?? 'Unknown position'} sub={who(app)} data-application={app.id}>
					{#snippet side()}
						{#if reply}<Chip tone={chipTone(reply)}>{chipText(reply)}</Chip>{/if}
						<span><span class="sr-only">Sent: </span>{app.applied_at
								? shortDate(app.applied_at)
								: 'Date not recorded'}</span>
					{/snippet}
					<p class="text-sm">
						{app.applied_at ? `Sent ${dateTime(app.applied_at)}.` : 'Date not recorded.'}
						{#if reply}
							{reply.text}{reply.date ? `, ${dateTime(reply.date)}` : ''}.
						{:else}
							No reply yet.
						{/if}
					</p>
					<div class="flex flex-col items-start">
						{@render posting(app)}
						{@render details(app, true)}
					</div>
				</Row>
			{/each}
		</Rows>
	{/if}
	{#if unsent.length}
		<p class="flex flex-wrap items-center gap-x-1 text-sm text-muted-foreground">
			{unsent.length} prepared and not recorded as sent.
			<Button kind="quiet" onclick={onboard}>see All Applications</Button>
		</p>
	{/if}
</Card>

{#if maybe.length}
	<section id="maybe-sent" aria-label="Maybe sent">
		<Card class="py-2 md:py-2.5">
			<Fold label="Maybe sent" count={maybe.length} bind:open={maybeOpen}>
				<p class="mb-2 text-muted-foreground">
					It is not known whether these arrived, and JobPilot does not apply to these jobs again.
				</p>
				<Rows>
					{#each maybe as app (app.id)}
						<Row
							title={app.job_title ?? 'Unknown position'}
							sub={who(app)}
							side={`Tried ${shortDate(app.created_at)}`}
							data-application={app.id}
						>
							<div class="[&_button]:min-h-11 [&_button]:text-sm">
								<SentButtons
									applicationId={app.id}
									job={app.job_title ?? 'this application'}
									onresolved={(_, application) => onresolved(application)}
								/>
							</div>
							<div class="flex flex-col items-start">
								{@render posting(app)}
								{@render details(app, false)}
							</div>
						</Row>
					{/each}
				</Rows>
			</Fold>
		</Card>
	</section>
{/if}
