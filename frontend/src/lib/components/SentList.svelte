<script lang="ts">
	import { ChevronRight } from 'lucide-svelte';
	import type { Application } from '$lib/types/api';
	import { Button, Card, Chip, Empty, Fold, Row, Rows } from '$lib/components/ui';
	import { givenUp } from '$lib/utils/trackerColumns';
	import SentButtons from './SentButtons.svelte';
	import StepTrace from './StepTrace.svelte';
	import {
		notConfirmed,
		proofText,
		replyOf,
		sentRows,
		unsentWord,
		webLink,
		type Reply
	} from '$lib/utils/sentList';
	import { dateTime, shortDate } from '$lib/utils/dates';

	/** What was sent to employers, and what nobody has confirmed. */
	let {
		applications,
		onresolved
	}: {
		applications: Application[];
		onresolved: (application: Application) => void;
	} = $props();

	const sent = $derived(sentRows(applications));
	const unsure = $derived(notConfirmed(applications));
	let unsureOpen = $state(false);

	const who = (app: Application) =>
		[app.company, app.location].filter(Boolean).join(' · ') || 'Company not recorded';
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
		{#if unsure.length}
			<Button kind="quiet" href="#maybe-sent" onclick={() => (unsureOpen = true)}>Show not confirmed</Button>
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
						{#if reply}<Chip tone={chipTone(reply)}>{reply.chip}</Chip>{/if}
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
</Card>

{#if unsure.length}
	<section id="maybe-sent" aria-label="Not confirmed">
		<Card class="py-2 md:py-2.5">
			<Fold label="Not confirmed" count={unsure.length} bind:open={unsureOpen}>
				<Rows>
					{#each unsure as app (app.id)}
						<Row
							title={app.job_title ?? 'Unknown position'}
							sub={who(app)}
							side={`${unsentWord(app.status)} ${shortDate(app.created_at)}`}
							data-application={app.id}
						>
							{#if app.status === 'needs_verification'}
								<p class="mb-3 max-w-[72ch] text-sm">
									It may have arrived, so JobPilot does not apply to this job again.
								</p>
							{/if}
							{#if !givenUp(app.notes)}
								<div class="[&_button]:min-h-11 [&_button]:text-sm">
									<SentButtons
										applicationId={app.id}
										job={app.job_title ?? 'this application'}
										onresolved={(_, application) => onresolved(application)}
									/>
								</div>
							{/if}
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
