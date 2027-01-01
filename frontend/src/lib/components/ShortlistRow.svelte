<script lang="ts" module>
	export type ApplyMode = 'auto' | 'manual' | 'skip';
</script>

<script lang="ts">
	import { untrack } from 'svelte';
	import { Button, Row } from '$lib/components/ui';
	import LinkPrompt from './LinkPrompt.svelte';
	import type { QueueMatch } from '$lib/types/api';

	/** One job of the shortlist: the reason first, then what the owner can do with it. */
	let {
		match,
		gone = '',
		picked,
		focused,
		mode,
		autoSubmitEnabled,
		asksLink,
		link = $bindable(''),
		linkProblem,
		ownLink,
		refusal,
		error,
		busy,
		onpick,
		onmode,
		onlabel,
		onlink
	}: {
		match: QueueMatch;
		/** Why it is among the hidden jobs: closed, refused or skipped. */
		gone?: string;
		picked: boolean;
		focused: boolean;
		mode: ApplyMode;
		autoSubmitEnabled: boolean;
		/** The employer's link is needed before Prepare. */
		asksLink: boolean;
		link?: string;
		linkProblem: string;
		/** The job has a link of its own that JobPilot may open. */
		ownLink: boolean;
		/** Why the server did not take this job. */
		refusal: string;
		/** Why Skip or a label did not work. */
		error: string;
		/** Skip or a label is on its way. */
		busy: boolean;
		onpick: (picked: boolean) => void;
		onmode: (mode: ApplyMode) => void;
		onlabel: (label: 'want' | 'reject' | null) => void;
		/** The owner wants to give another link, or not any more. */
		onlink?: (other: boolean) => void;
	} = $props();

	const closed = $derived(match.triage === 'closed');
	const judged = $derived(['apply', 'maybe', 'skip'].includes(match.triage ?? ''));

	/** Opened by a press, by the keyboard focus, or by something that must be seen. */
	let shown = $state(false);
	const forced = $derived(!!refusal || !!error || (asksLink && picked));
	/** The focus opened it, so it closes when the focus moves on. A press makes it the owner's. */
	let byFocus = false;
	$effect(() => {
		if (focused) {
			byFocus ||= !untrack(() => shown);
			shown = true;
		} else if (byFocus) {
			byFocus = false;
			shown = untrack(() => forced);
		}
	});
	$effect(() => {
		if (forced) shown = true;
	});

	const meta = $derived(
		[
			match.job.company,
			match.job.location,
			match.provisional ? 'title only' : '',
			match.location_unverified ? 'location not checked' : '',
			asksLink && !picked && !closed ? "needs the employer's link" : ''
		]
			.filter(Boolean)
			.join(' · ')
	);
	const small =
		'inline-flex min-h-11 items-center justify-center rounded-pill px-4 text-sm font-semibold transition-colors disabled:opacity-50';
	const chosen = (on: boolean) => (on ? 'bg-primary/10 text-primary' : 'bg-press hover:bg-muted');
</script>

<Row
	id="job-{match.id}"
	title={match.job.title}
	sub={meta}
	class="scroll-my-24 rounded-[14px] {focused ? 'ring-2 ring-primary' : ''}"
	bind:open={() => shown, (value) => {
		shown = value;
		byFocus = false;
	}}
>
	{#snippet before()}
		{#if closed}
			<span class="-ml-2.5 w-11"></span>
		{:else}
			<label class="-ml-2.5 flex min-h-11 w-11 cursor-pointer items-center justify-center">
				<input
					type="checkbox"
					class="check"
					checked={picked}
					onchange={(e) => onpick(e.currentTarget.checked)}
					aria-label="Pick {match.job.title}, {match.job.company}"
				/>
			</label>
		{/if}
	{/snippet}
	{#snippet side()}
		{#if gone}<span>{gone}</span>{/if}
		<span
			class="text-sm font-semibold {match.score >= 80
				? 'text-green-600 dark:text-green-400'
				: match.score >= 60
					? 'text-yellow-600 dark:text-yellow-400'
					: 'text-red-600 dark:text-red-400'}"
		>
			{Math.round(match.score)}%
		</span>
	{/snippet}

	<div class="space-y-3">
		{#if match.triage_reason}<p class="max-w-[72ch] break-words text-sm">{match.triage_reason}</p>{/if}
		{#if match.triage_quote}
			<p class="line-clamp-3 max-w-[72ch] break-words text-xs text-muted-foreground">“{match.triage_quote}”</p>
		{/if}
		{#if match.triage_missing?.length}
			<p class="break-words text-sm text-amber-600 dark:text-amber-400">Missing: {match.triage_missing.join(', ')}</p>
		{/if}
		{#if match.provisional || match.location_unverified}
			<p class="text-xs text-muted-foreground">
				{[match.provisional ? 'Scored on the title only' : '', match.location_unverified ? 'Location unverified' : '']
					.filter(Boolean)
					.join(' · ')}
			</p>
		{/if}

		{#if refusal}
			<p role="alert" class="break-words rounded-[14px] bg-amber-500/15 px-3.5 py-2.5 text-sm">
				{refusal}
				{#if !asksLink}<a href="/tracker" class="font-semibold text-primary hover:underline">Open the tracker</a>{/if}
			</p>
		{/if}
		{#if asksLink && picked}
			<div>
				<LinkPrompt matchId={match.id} bind:value={link} problem={linkProblem} posting={match.job.url} />
				{#if ownLink && onlink}
					<Button kind="quiet" onclick={() => onlink(false)}>Keep the job's own link</Button>
				{/if}
			</div>
		{:else if picked && onlink}
			<Button kind="quiet" onclick={() => onlink(true)} aria-describedby="job-{match.id}-title">
				Use another application link
			</Button>
		{/if}
		{#if error}<p role="alert" class="break-words text-sm text-red-600 dark:text-red-400">{error}</p>{/if}

		<div class="flex flex-wrap items-center gap-x-5 gap-y-2">
			<a
				href="/jobs/{match.id}"
				aria-describedby="job-{match.id}-title"
				class="{small} bg-press hover:bg-muted"
			>
				Open the job
			</a>
			<span id="job-{match.id}-title" class="sr-only">{match.job.title}</span>
			{#if !closed}
				{#if judged}
					<div class="flex items-center gap-2" role="group" aria-label="Is {match.job.title} a good match?">
						<span class="text-sm text-muted-foreground">Good match?</span>
						{#each [['want', 'Yes'], ['reject', 'No']] as const as [label, text]}
							{@const on = match.owner_label === label}
							<button
								type="button"
								aria-pressed={on}
								disabled={busy}
								onclick={() => onlabel(on ? null : label)}
								class="{small} {chosen(on)}"
							>
								{text}
							</button>
						{/each}
					</div>
				{/if}
				<div class="flex flex-wrap gap-2">
					{#if autoSubmitEnabled}
						{#each [['auto', 'Auto'], ['manual', 'Manual']] as const as [m, label]}
							<button
								type="button"
								aria-pressed={mode === m}
								onclick={() => onmode(m)}
								class="{small} {chosen(mode === m)}"
							>
								{label}
							</button>
						{/each}
					{/if}
					<button
						type="button"
						disabled={busy}
						onclick={() => onmode('skip')}
						aria-describedby="job-{match.id}-title"
						title="Take this job off the queue"
						class="{small} bg-press hover:bg-muted"
					>
						Skip
					</button>
				</div>
			{/if}
		</div>
	</div>
</Row>
