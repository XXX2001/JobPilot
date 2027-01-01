<script lang="ts" module>
	import { atMostEvery } from '$lib/utils/prepare';

	// One pause for the whole app: leaving the page and opening it again does not shorten it.
	let current: (() => void) | null = null;
	const gate = atMostEvery(10_000, () => current?.());
</script>

<script lang="ts">
	import { onDestroy, onMount, tick } from 'svelte';
	import { Loader2, X } from 'lucide-svelte';
	import { apiFetch } from '$lib/api';
	import LinkPrompt from './LinkPrompt.svelte';
	import OpenQuestions, { type Drafts } from './OpenQuestions.svelte';
	import PhoneLink from './PhoneLink.svelte';
	import SentButtons from './SentButtons.svelte';
	import StepTrace from './StepTrace.svelte';
	import type { PrepareCheck, PreparePause, PrepareQueue, PrepareRequest, SignedInSites } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';
	import {
		errorBody,
		groupRequests,
		knownAnswers,
		linkFailed,
		linkProblem,
		localTime,
		newAnswers,
		reasonText,
		refreshDelay
	} from '$lib/utils/prepare';
	import { needsUserAction } from '$lib/utils/trackerColumns';

	/** The forms JobPilot fills, and what each one needs from the owner. Refreshes itself. */
	let {
		requests = $bindable([]),
		enabled = $bindable(null),
		sites,
		onreleased
	}: {
		requests?: PrepareRequest[];
		/** Whether a form model is chosen; null until the server has answered. */
		enabled?: boolean | null;
		sites: SignedInSites | null;
		/** The queue may have changed: jobs left this list, or the owner comes back to the page. */
		onreleased: () => Promise<void>;
	} = $props();

	type Outcome = PrepareCheck['checked'][number]['outcome'];
	interface Notice {
		id: number;
		text: string;
		/** The form can be prepared again. */
		again?: PrepareRequest;
	}

	let pause = $state<PreparePause | null>(null);
	let loadError = $state('');
	let errors = $state<Record<number, string>>({});
	let busy = $state<number | null>(null);
	let outcomes = $state<Record<number, Outcome>>({});
	let notices = $state<Notice[]>([]);
	let drafts = $state<Drafts>({});
	/** Another link for a second attempt, by request. */
	let links = $state<Record<number, { open: boolean; text: string; problem: string }>>({});
	const linkOf = (row: PrepareRequest) =>
		links[row.id] ?? { open: linkFailed(row), text: '', problem: '' };
	const noticeOf = (id: number) => document.getElementById(`notice-${id}`);

	const groups = $derived(groupRequests(requests));
	const waiting = $derived([
		...groups.ready,
		...groups.questions,
		...groups.signin,
		...groups.failed
	]);

	let started = 0;
	let shown = 0;
	let timer: ReturnType<typeof setTimeout> | null = null;
	let gone = false;

	/** Read the queue again. Answers that arrive out of order are dropped. */
	export async function load(): Promise<void> {
		const turn = ++started;
		try {
			const queue = await apiFetch<PrepareQueue>('/api/prepare');
			if (gone || turn < shown) return;
			shown = turn;
			loadError = '';
			const next = queue.requests ?? [];
			if (requests.some((old) => !next.some((row) => row.id === old.id))) await onreleased();
			if (turn < shown) return;
			requests = next;
			pause = queue.pause ?? null;
			enabled = queue.enabled ?? null;
		} catch (e) {
			if (turn >= shown) loadError = errorText(e);
		} finally {
			schedule();
		}
	}

	function schedule() {
		if (timer) clearTimeout(timer);
		const delay = refreshDelay(requests);
		timer =
			gone || delay === null
				? null
				: setTimeout(() => (document.hidden ? schedule() : load()), delay);
	}

	/** The owner comes back: read the waiting tabs once, then the queue. */
	async function comeBack() {
		const open = waiting.filter((row) => needsUserAction(row.application_status ?? ''));
		if (open.length) {
			try {
				const { checked } = await apiFetch<PrepareCheck>('/api/prepare/check', { method: 'POST' });
				outcomes = Object.fromEntries((checked ?? []).map((row) => [row.id, row.outcome]));
				for (const row of open) {
					if (outcomes[row.id] === 'confirmed') tell(`The site confirmed “${row.title}”: sent.`);
				}
			} catch {
				// The list below still asks. A tab that could not be read proves nothing.
			}
		}
		await Promise.all([load(), onreleased()]);
	}
	const visible = () => {
		if (!document.hidden) gate.ask();
	};

	let noticeId = 0;
	const tell = (text: string, again?: PrepareRequest): number => {
		notices = [...notices.slice(-2), { id: ++noticeId, text, again }];
		return noticeId;
	};
	const dismiss = (id: number) => (notices = notices.filter((notice) => notice.id !== id));

	async function close(row: PrepareRequest) {
		if (busy !== null) return;
		busy = row.id;
		errors[row.id] = '';
		try {
			const closed = await apiFetch<PrepareRequest>(`/api/prepare/${row.id}/close`, {
				method: 'POST'
			});
			// The server reads the tab before it closes it.
			if (closed.application_status === 'applied') tell(`The site confirmed “${row.title}”: sent.`);
			else if (row.status === 'filling') tell(`“${row.title}” stops at its next step.`);
			await load();
		} catch (e) {
			errors[row.id] = errorText(e);
		} finally {
			busy = null;
		}
	}

	/** The same job, with the link it had or with the one the owner pastes now. */
	async function again(row: PrepareRequest, notice?: Notice) {
		if (busy !== null) return;
		const link = linkOf(row);
		if (link.open) {
			link.problem = linkProblem(link.text, sites);
			links[row.id] = link;
			if (link.problem) return focusLink(row);
		}
		busy = row.id;
		errors[row.id] = '';
		try {
			await apiFetch('/api/prepare', {
				method: 'POST',
				body: JSON.stringify({
					match_ids: [row.job_match_id],
					links: { [row.job_match_id]: link.open ? link.text.trim() : row.apply_url }
				})
			});
			if (notice) dismiss(notice.id);
			delete links[row.id];
			await load();
		} catch (e) {
			errors[row.id] = errorText(e);
			if (errorBody(e).needs_link) links[row.id] = { ...link, open: true };
		} finally {
			busy = null;
		}
	}

	async function focusLink(row: PrepareRequest) {
		await tick();
		document.querySelector<HTMLInputElement>(`[data-link="${row.job_match_id}"]`)?.focus();
	}

	function toggleLink(row: PrepareRequest) {
		const link = linkOf(row);
		links[row.id] = { ...link, open: !link.open, problem: '' };
		if (!link.open) focusLink(row);
	}

	async function resolved(row: PrepareRequest, outcome: 'sent' | 'not_sent') {
		const id =
			outcome === 'sent'
				? tell(`“${row.title}” is marked as sent.`)
				: tell(`“${row.title}” is back in the list.`, row);
		await load();
		await tick();
		// The pressed button is gone. The view moves only when the notice has something to press.
		noticeOf(id)?.focus({ preventScroll: outcome === 'sent' });
	}

	function badge(row: PrepareRequest): [string, string] {
		const amber = 'bg-amber-500/10 text-amber-600 dark:text-amber-400';
		if (row.waiting_for === 'signin') return ['Sign in', amber];
		if (row.waiting_for === 'captcha') return ['CAPTCHA', amber];
		if (row.status === 'ready') return ['Ready to send', 'bg-green-500/10 text-green-600 dark:text-green-400'];
		if (row.status === 'failed') return ['Stopped', 'bg-red-500/10 text-red-600 dark:text-red-400'];
		const count = row.questions.length;
		return [count ? `${count} question${count === 1 ? '' : 's'}` : 'To finish', amber];
	}

	onMount(async () => {
		current = comeBack;
		window.addEventListener('focus', gate.ask);
		document.addEventListener('visibilitychange', visible);
		await load();
		// Opening the page is coming back too: the tab may show a confirmation by now.
		if (!gone && waiting.length) gate.ask();
	});
	onDestroy(() => {
		gone = true;
		if (current === comeBack) current = null;
		if (timer) clearTimeout(timer);
		if (typeof window === 'undefined') return;
		window.removeEventListener('focus', gate.ask);
		document.removeEventListener('visibilitychange', visible);
	});

	const quiet =
		'text-muted-foreground hover:text-foreground rounded-md px-2 py-2 text-xs transition-colors disabled:opacity-50 sm:py-1.5';
</script>

{#snippet error(id: number)}
	{#if errors[id]}<p role="alert" class="break-words text-xs text-red-600 dark:text-red-400">{errors[id]}</p>{/if}
{/snippet}

{#snippet retry(row: PrepareRequest, text: string, notice?: Notice)}
	{@const link = linkOf(row)}
	<div class="min-w-0 {link.open ? 'basis-full' : ''} space-y-2">
		{#if link.open}
			<LinkPrompt
				matchId={row.job_match_id}
				bind:value={() => link.text, (value) => (links[row.id] = { ...link, text: value, problem: '' })}
				problem={link.problem}
				posting="/jobs/{row.job_match_id}"
			/>
		{/if}
		<div class="flex flex-wrap items-center gap-2">
			<button
				type="button"
				disabled={busy !== null || enabled === false}
				onclick={() => again(row, notice)}
				aria-describedby={notice ? `notice-${notice.id}` : `request-${row.id}`}
				class="border-primary/50 text-primary hover:bg-primary/10 rounded-md border px-3 py-2 text-xs font-medium transition-colors disabled:opacity-50 sm:py-1.5"
			>
				{text}
			</button>
			<button type="button" onclick={() => toggleLink(row)} class={quiet}>
				{link.open ? 'Use the same link' : 'Use another link'}
			</button>
		</div>
	</div>
{/snippet}

<div role="status" class="max-w-3xl">
	{#each notices as notice (notice.id)}
		<div
			id="notice-{notice.id}"
			tabindex="-1"
			class="border-border bg-card mb-3 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border px-3 py-2 text-xs"
		>
			<p class="min-w-0 flex-1 break-words">{notice.text}</p>
			<button
				type="button"
				onclick={() => dismiss(notice.id)}
				aria-label="Dismiss"
				class="text-muted-foreground hover:text-foreground p-2"
			>
				<X size={13} />
			</button>
			{#if notice.again}
				<div class="basis-full space-y-2">
					{@render retry(notice.again, 'Prepare it again', notice)}
					{@render error(notice.again.id)}
				</div>
			{/if}
		</div>
	{/each}
</div>

{#if loadError}
	<div role="alert" class="mb-4 flex max-w-3xl flex-wrap items-center gap-3 rounded-md border border-red-500/20 bg-red-500/10 px-3 py-2 text-xs text-red-600 dark:text-red-400">
		<p class="min-w-0 flex-1 break-words">The prepared forms could not be read. {loadError}</p>
		<button type="button" onclick={load} class="font-medium underline">Try again</button>
	</div>
{/if}

{#if waiting.length}
	<section aria-labelledby="waiting-title" class="mb-6 max-w-3xl">
		<h2 id="waiting-title" class="text-sm font-semibold tracking-tight">
			Waiting for you ({waiting.length})
		</h2>
		<p class="text-muted-foreground mb-2 mt-0.5 text-xs">
			Check each form in the JobPilot Chrome and press send there. Then come back here.
		</p>
		<ul class="space-y-2">
			{#each waiting as row (row.id)}
				{@const [label, colour] = badge(row)}
				{@const reason = reasonText(row)}
				{@const fresh = newAnswers(row)}
				{@const known = knownAnswers(row)}
				{@const asks = row.application_id !== null && needsUserAction(row.application_status ?? '')}
				<li class="bg-card border-border space-y-3 rounded-lg border px-4 py-3" data-request={row.id}>
					<div class="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
						<div class="min-w-0">
							<h3 id="request-{row.id}" class="break-words text-sm font-medium">{row.title}</h3>
							<p class="text-muted-foreground break-words text-xs">{row.company} · tab {row.host}</p>
						</div>
						<span class="shrink-0 rounded px-1.5 py-0.5 text-xs {colour}">{label}</span>
					</div>

					{#if reason.text}<p class="break-words text-xs">{reason.text}</p>{/if}
					{#if row.accepted_terms?.length}
						<p class="break-words text-xs">Accepted for you: {row.accepted_terms.join('; ')}</p>
					{/if}
					{#if row.cv_note}<p class="text-muted-foreground break-words text-xs">CV: {row.cv_note}</p>{/if}
					{#if row.waiting_for}
						<p class="text-muted-foreground text-xs">
							Do it in the tab. Then finish the form there yourself, or press Not sent and prepare it
							again.
						</p>
					{/if}

					<OpenQuestions questions={row.questions} {drafts} onanswered={load} />

					{#if fresh.length}
						<div class="text-xs">
							<p class="font-medium">New answers to check</p>
							<dl class="mt-1 space-y-1.5">
								{#each fresh as answer}
									<div>
										<dt class="text-muted-foreground break-words">
											{answer.question}
											{#if answer.written}<span class="text-amber-600 dark:text-amber-400">(written by {answer.model || 'the model'})</span>{/if}
										</dt>
										<dd class="whitespace-pre-wrap break-words">{answer.value}</dd>
									</div>
								{/each}
							</dl>
						</div>
					{/if}
					{#if known.length || reason.details}
						<details class="text-xs">
							<summary class="text-muted-foreground hover:text-foreground w-fit cursor-pointer">
								{known.length
									? `${known.length} known answer${known.length === 1 ? '' : 's'}`
									: 'What was filled'}
							</summary>
							{#if known.length}
								<dl class="mt-1.5 space-y-1">
									{#each known as answer}
										<div class="break-words">
											<dt class="text-muted-foreground inline">{answer.question}:</dt>
											<dd class="inline">{answer.value}</dd>
										</div>
									{/each}
								</dl>
							{/if}
							{#if reason.details}
								<p class="text-muted-foreground mt-1.5 break-words">{reason.details}</p>
							{/if}
						</details>
					{/if}

					<StepTrace requestId={row.id} steps={row.steps} />

					<div class="border-border/60 space-y-2 border-t pt-3">
						{#if asks && row.application_id !== null}
							{#if outcomes[row.id] === 'closed'}
								<p class="text-xs text-amber-600 dark:text-amber-400">Its tab is closed. Did you send it?</p>
							{:else if outcomes[row.id] === 'unreadable'}
								<p class="text-xs text-amber-600 dark:text-amber-400">JobPilot cannot read its tab. Did you send it?</p>
							{/if}
						{/if}
						<div class="flex flex-wrap items-start gap-2">
							{#if asks && row.application_id !== null}
								<SentButtons
									applicationId={row.application_id}
									job={row.title}
									onresolved={(outcome) => resolved(row, outcome)}
								/>
							{:else if row.status === 'failed'}
								{@render retry(row, 'Try again')}
							{/if}
							<button
								type="button"
								disabled={busy !== null}
								onclick={() => close(row)}
								aria-describedby="request-{row.id}"
								title={asks
									? 'Closes its tab. The application stays in the tracker, where you can still say Sent or Not sent'
									: 'Takes it off this list'}
								class="{quiet} ml-auto"
							>
								{asks ? 'Close its tab, decide later' : 'Close'}
							</button>
						</div>
						{@render error(row.id)}
					</div>
				</li>
			{/each}
		</ul>
	</section>
{/if}

{#if groups.ended.length}
	<details class="mb-6 max-w-3xl">
		<summary class="w-fit cursor-pointer text-sm font-semibold tracking-tight">
			Ended without a confirmed application ({groups.ended.length})
		</summary>
		<p class="text-muted-foreground mb-2 mt-0.5 text-xs">
			JobPilot picked these jobs and closed their tabs. There is nothing for you to do. Where it says
			"Not sent", JobPilot tries once more after a day or after an update.
		</p>
		<ul class="border-border bg-card divide-border divide-y rounded-lg border">
			{#each groups.ended.toReversed() as row (row.id)}
				<li class="space-y-1 px-4 py-2" data-request={row.id}>
					<div class="flex flex-wrap items-baseline justify-between gap-x-3">
						<h3 id="request-{row.id}" class="min-w-0 break-words text-sm font-medium">{row.title}</h3>
						<button type="button" disabled={busy !== null} onclick={() => close(row)} aria-describedby="request-{row.id}" title="Takes it off this list, and its next try too" class={quiet}>Close</button>
					</div>
					<p class="text-muted-foreground break-words text-xs">{row.company} · {row.host}</p>
					<p class="break-words text-xs">{reasonText(row).text}</p>
					<StepTrace requestId={row.id} steps={row.steps} />
					{@render error(row.id)}
				</li>
			{/each}
		</ul>
	</details>
{/if}

{#if groups.working.length}
	<section aria-labelledby="working-title" class="mb-6 max-w-3xl">
		<h2 id="working-title" class="text-sm font-semibold tracking-tight">
			JobPilot fills these ({groups.working.length})
		</h2>
		{#if pause && pause.reason !== 'filling' && !(pause.reason === 'form_model' && enabled === false)}
			<p class="mt-0.5 break-words text-xs text-amber-600 dark:text-amber-400">
				{pause.message}{#if pause.until}&nbsp;Next form: {localTime(pause.until)}.{/if}
			</p>
		{/if}
		<ul class="border-border bg-card divide-border mt-2 divide-y rounded-lg border">
			{#each groups.working as row (row.id)}
				<li class="px-4 py-2">
					<div class="flex items-center gap-3">
						{#if row.handover}
							<span class="h-3.5 w-3.5 shrink-0 rounded-full bg-amber-500" aria-hidden="true"></span>
						{:else if row.status === 'filling'}
							<Loader2 size={14} class="text-primary shrink-0 animate-spin" aria-hidden="true" />
						{:else}
							<span class="border-border h-3.5 w-3.5 shrink-0 rounded-full border" aria-hidden="true"
							></span>
						{/if}
						<p class="min-w-0 flex-1 text-xs">
							<span class="block break-words font-medium">{row.title}</span>
							<span class="text-muted-foreground block break-words">
								{row.company} · {row.handover ? 'waits for you' : row.status === 'filling' ? 'filling now' : 'waits for its turn'}{row.auto_picked ? ' · picked by JobPilot' : ''}
							</span>
						</p>
						<button
							type="button"
							disabled={busy !== null}
							onclick={() => close(row)}
							aria-label="{row.status === 'filling' ? 'Stop' : 'Remove'} {row.title}"
							class="{quiet} shrink-0"
						>
							{row.status === 'filling' ? 'Stop' : 'Remove'}
						</button>
					</div>
					{#if row.handover}<PhoneLink requestId={row.id} handover={row.handover} />{/if}
					{#if row.status === 'filling'}
						<div class="mt-1 pl-6"><StepTrace requestId={row.id} steps={row.steps} /></div>
					{/if}
					{@render error(row.id)}
				</li>
			{/each}
		</ul>
	</section>
{/if}
