<script lang="ts" module>
	export type ApplyMode = 'auto' | 'manual' | 'skip';
</script>

<script lang="ts">
	import { MousePointer, X, Zap } from 'lucide-svelte';
	import LinkPrompt from './LinkPrompt.svelte';
	import type { QueueMatch } from '$lib/types/api';

	/** One job of the shortlist: the reason first, then what the owner can do with it. */
	let {
		match,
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
	const pale = $derived(
		!picked && match.owner_label !== 'want' && (match.triage === 'skip' || closed)
	);
	const small =
		'rounded border px-2.5 py-2 text-xs transition-colors flex items-center gap-1 text-muted-foreground hover:text-foreground disabled:opacity-50 sm:px-2 sm:py-1';
</script>

<div
	id="job-{match.id}"
	class="bg-card border-border scroll-my-24 rounded-lg border px-3 py-3 sm:px-4 {pale
		? 'opacity-90 focus-within:opacity-100 hover:opacity-100'
		: ''} {focused ? 'ring-2 ring-primary ring-offset-1 ring-offset-background' : ''}"
>
	<div class="flex items-start gap-3">
		{#if closed}
			<span class="w-4 shrink-0"></span>
		{:else}
			<input
				type="checkbox"
				checked={picked}
				onchange={(e) => onpick(e.currentTarget.checked)}
				aria-label="Pick {match.job.title}, {match.job.company}"
				class="accent-primary mt-0.5 h-4 w-4 shrink-0 cursor-pointer"
			/>
		{/if}
		<div class="min-w-0 flex-1 space-y-1">
			<div class="flex items-start justify-between gap-3">
				<div class="min-w-0">
					<a id="job-{match.id}-title" href="/jobs/{match.id}" class="block break-words text-sm font-medium hover:underline"
						>{match.job.title}</a
					>
					<p class="text-muted-foreground break-words text-xs">
						{match.job.company}{match.job.location ? ` · ${match.job.location}` : ''}{match.provisional
							? ' · scored on the title only'
							: ''}{match.location_unverified ? ' · location unverified' : ''}
					</p>
				</div>
				<span
					class="shrink-0 text-sm font-bold {match.score >= 80
						? 'text-green-600 dark:text-green-400'
						: match.score >= 60
							? 'text-yellow-600 dark:text-yellow-400'
							: 'text-red-600 dark:text-red-400'}"
				>
					{Math.round(match.score)}%
				</span>
			</div>

			{#if match.triage_reason}<p class="break-words text-xs">{match.triage_reason}</p>{/if}
			{#if match.triage_quote}
				<p class="text-muted-foreground line-clamp-2 break-words text-xs italic">
					“{match.triage_quote}”
				</p>
			{/if}
			{#if match.triage_missing?.length}
				<p class="break-words text-xs text-amber-600 dark:text-amber-400">Missing: {match.triage_missing.join(', ')}</p>
			{/if}

			{#if refusal}
				<p role="alert" class="break-words rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1.5 text-xs">
					{refusal}
					{#if !asksLink}<a href="/tracker" class="text-primary font-medium hover:underline">Open the tracker</a>{/if}
				</p>
			{/if}
			{#if asksLink && picked}
				<div class="pt-1">
					<LinkPrompt matchId={match.id} bind:value={link} problem={linkProblem} posting={match.job.url} />
					{#if ownLink && onlink}
						<button
							type="button"
							onclick={() => onlink(false)}
							class="text-muted-foreground hover:text-foreground py-2 text-xs hover:underline sm:py-1"
						>
							Keep the job's own link
						</button>
					{/if}
				</div>
			{:else if asksLink && !closed}
				<p class="text-muted-foreground text-xs">Needs the employer's link</p>
			{:else if picked && onlink}
				<button
					type="button"
					onclick={() => onlink(true)}
					aria-describedby="job-{match.id}-title"
					class="text-muted-foreground hover:text-foreground py-2 text-xs hover:underline sm:py-0"
				>
					Use another application link
				</button>
			{/if}
			{#if error}<p role="alert" class="break-words text-xs text-red-600 dark:text-red-400">{error}</p>{/if}

			{#if !closed}
				<div class="flex flex-wrap items-center gap-x-4 gap-y-2 pt-1">
					{#if judged}
						<div class="flex items-center gap-1 text-xs" role="group" aria-label="Is {match.job.title} a good match?">
							<span class="text-muted-foreground mr-1">Good match?</span>
							{#each [['want', 'Yes'], ['reject', 'No']] as const as [label, text]}
								{@const on = match.owner_label === label}
								<button
									type="button"
									aria-pressed={on}
									disabled={busy}
									onclick={() => onlabel(on ? null : label)}
									class="{small} {on ? 'border-primary/50 bg-primary/10 text-primary' : 'border-border'}"
								>
									{text}
								</button>
							{/each}
						</div>
					{/if}
					<div class="ml-auto flex gap-1">
						{#if autoSubmitEnabled}
							{#each [['auto', 'Auto', Zap], ['manual', 'Manual', MousePointer]] as const as [m, label, Icon]}
								<button
									type="button"
									aria-pressed={mode === m}
									onclick={() => onmode(m)}
									class="{small} {mode === m
										? 'border-primary/50 bg-primary/10 text-primary'
										: 'border-border'}"
								>
									<Icon size={11} />{label}
								</button>
							{/each}
						{/if}
						<button
							type="button"
							disabled={busy}
							onclick={() => onmode('skip')}
							aria-describedby="job-{match.id}-title"
							title="Take this job off the queue"
							class="{small} border-border"
						>
							<X size={11} />Skip
						</button>
					</div>
				</div>
			{/if}
		</div>
	</div>
</div>
