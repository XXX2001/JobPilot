<script lang="ts" module>
	import { atMostEvery } from '$lib/utils/prepare';

	// One pause for the whole app: leaving the page and opening it again does not shorten it.
	let current: (() => void) | null = null;
	const gate = atMostEvery(10_000, () => current?.());
</script>

<script lang="ts">
	import { onDestroy, onMount, tick } from 'svelte';
	import type { Snippet } from 'svelte';
	import { Button, Card, Chip, Fold, Lead, Notice, Row, Rows } from '$lib/components/ui';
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
		refreshDelay,
		serverDate
	} from '$lib/utils/prepare';
	import { needsUserAction } from '$lib/utils/trackerColumns';

	/** The forms JobPilot fills, and what each one needs from the owner. Refreshes itself. */
	let {
		requests = $bindable([]),
		enabled = $bindable(null),
		sites,
		onreleased,
		top,
		children
	}: {
		requests?: PrepareRequest[];
		/** Whether a form model is chosen; null until the server has answered. */
		enabled?: boolean | null;
		sites: SignedInSites | null;
		/** The queue may have changed: jobs left this list, or the owner comes back to the page. */
		onreleased: () => Promise<void>;
		/** Stands under the sentence on top. */
		top?: Snippet;
		/** Stands between the forms in line and those that were not sent. */
		children?: Snippet;
	} = $props();

	type Outcome = PrepareCheck['checked'][number]['outcome'];
	interface Said {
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
	let notices = $state<Said[]>([]);
	/** The queue was read at least once. */
	let read = $state(false);
	/** Rows in line that the owner opened: a refresh must not close them. */
	let opened = $state<Record<number, boolean>>({});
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
			read = true;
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
	async function again(row: PrepareRequest, notice?: Said) {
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

	const asks = (row: PrepareRequest) =>
		row.application_id !== null && needsUserAction(row.application_status ?? '');

	/** Filled forms whose tab is open. */
	const open = $derived(waiting.filter((row) => row.status !== 'failed'));
	/** Forms that may have been sent: nobody but the owner can know. */
	const doubtful = $derived(waiting.filter((row) => row.status === 'failed' && asks(row)));
	/** Forms that ended without being sent, the latest first. */
	const notSent = $derived([
		...waiting.filter((row) => row.status === 'failed' && !asks(row)),
		...groups.ended.toReversed()
	]);
	const FIRST = 5;

	const next = $derived(groups.working[0]);
	const headline = $derived(
		!next
			? 'No form is in line.'
			: next.status === 'filling' && !next.handover
				? `JobPilot is filling the form for ${next.title} at ${next.company}.`
				: `Next in line: ${next.title} at ${next.company}.`
	);
	const after = $derived(
		[
			notSent.length ? `${notSent.length} form${notSent.length === 1 ? ' was' : 's were'} not sent.` : '',
			pause?.until && pause.reason !== 'filling' ? `Next form: ${localTime(pause.until)}.` : ''
		]
			.filter(Boolean)
			.join(' ')
	);

	function badge(row: PrepareRequest): [string, 'good' | 'warn' | 'bad'] {
		if (row.waiting_for === 'signin') return ['Sign in', 'warn'];
		if (row.waiting_for === 'captcha') return ['CAPTCHA', 'warn'];
		if (row.status === 'ready') return ['Ready to send', 'good'];
		if (row.status === 'failed') return ['Stopped', 'bad'];
		const count = row.questions.length;
		return [count ? `${count} question${count === 1 ? '' : 's'}` : 'To finish', 'warn'];
	}

	/** The reason in a few words, for the closed row. */
	function brief(row: PrepareRequest): string {
		const [first = ''] = reasonText(row).text.split(/(?<=[.:;])\s/);
		// The card already says "Not sent".
		const said = first.replace(/[.:;]$/, '');
		let words = said;
		if (said === 'Not sent') words = reasonText(row).text.replace(/^Not sent:\s*/, '').replace(/\.$/, '');
		words = words.charAt(0).toUpperCase() + words.slice(1);
		return words.length > 70 ? `${words.slice(0, 68).trimEnd()}…` : words;
	}
	const day = (row: PrepareRequest) =>
		serverDate(row.finished_at ?? row.requested_at).toLocaleDateString('en-GB', {
			day: 'numeric',
			month: 'short'
		});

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
</script>

{#snippet error(id: number)}
	{#if errors[id]}<p role="alert" class="break-words text-sm text-red-600 dark:text-red-400">{errors[id]}</p>{/if}
{/snippet}

{#snippet retry(row: PrepareRequest, text: string, notice?: Said)}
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
			<Button
				disabled={busy !== null || enabled === false}
				onclick={() => again(row, notice)}
				aria-describedby={notice ? `notice-${notice.id}` : `request-${row.id}`}
			>
				{text}
			</Button>
			<Button kind="quiet" onclick={() => toggleLink(row)}>
				{link.open ? 'Use the same link' : 'Use another link'}
			</Button>
		</div>
	</div>
{/snippet}

<!-- A form whose owner can still act on it: an open tab, or one that may have been sent. -->
{#snippet form(row: PrepareRequest)}
	{@const [label, tone] = badge(row)}
	{@const reason = reasonText(row)}
	{@const fresh = newAnswers(row)}
	{@const known = knownAnswers(row)}
	<Row
		title={row.title}
		sub={row.status === 'failed' ? row.company : `${row.company} · ${brief(row) || 'filled'}`}
		data-request={row.id}
	>
		{#snippet side()}
			{#if row.status === 'failed'}{day(row)}{:else}<Chip {tone}>{label}</Chip>{/if}
		{/snippet}
		<div class="space-y-3">
			<span id="request-{row.id}" class="sr-only">{row.title}</span>
			{#if reason.text}<p class="max-w-[72ch] break-words text-sm">{reason.text}</p>{/if}
			<p class="break-words text-xs text-muted-foreground">Tab: {row.host}</p>
			{#if row.accepted_terms?.length}
				<p class="max-w-[72ch] break-words text-sm">Accepted for you: {row.accepted_terms.join('; ')}</p>
			{/if}
			{#if row.cv_note}<p class="break-words text-xs text-muted-foreground">CV: {row.cv_note}</p>{/if}
			{#if row.status === 'ready' && !row.waiting_for}
				<p class="text-sm text-muted-foreground">Send it in its tab in the JobPilot Chrome.</p>
			{/if}
			{#if row.waiting_for}
				<p class="max-w-[72ch] text-sm text-muted-foreground">
					Do it in the tab. Then finish the form there yourself, or press Not sent and prepare it again.
				</p>
			{/if}

			<OpenQuestions questions={row.questions} {drafts} onanswered={load} />

			{#if fresh.length || known.length || reason.details}
				<Fold>
					<div class="max-w-[72ch] space-y-3.5">
						{#if fresh.length}
							<div>
								<p class="font-semibold">New answers</p>
								<dl class="mt-1.5 space-y-2.5">
									{#each fresh as answer}
										<div>
											<dt class="break-words text-muted-foreground">
												{answer.question}
												{#if answer.written}(written by {answer.model || 'the model'}){/if}
											</dt>
											<dd class="whitespace-pre-wrap break-words">{answer.value}</dd>
										</div>
									{/each}
								</dl>
							</div>
						{/if}
						{#if known.length}
							<div>
								<p class="font-semibold">{known.length} known answer{known.length === 1 ? '' : 's'}</p>
								<dl class="mt-1.5 space-y-1.5">
									{#each known as answer}
										<div class="break-words">
											<dt class="inline text-muted-foreground">{answer.question}:</dt>
											<dd class="inline">{answer.value}</dd>
										</div>
									{/each}
								</dl>
							</div>
						{/if}
						{#if reason.details}
							<p class="break-words text-muted-foreground">{reason.details}</p>
						{/if}
					</div>
				</Fold>
			{/if}

			<StepTrace requestId={row.id} steps={row.steps} />

			{#if asks(row)}
				{#if outcomes[row.id] === 'closed'}
					<p class="text-sm text-amber-600 dark:text-amber-400">Its tab is closed. Did you send it?</p>
				{:else if outcomes[row.id] === 'unreadable'}
					<p class="text-sm text-amber-600 dark:text-amber-400">JobPilot cannot read its tab. Did you send it?</p>
				{/if}
			{/if}
			<div class="flex flex-wrap items-start gap-2">
				{#if asks(row) && row.application_id !== null}
					<SentButtons
						applicationId={row.application_id}
						job={row.title}
						onresolved={(outcome) => resolved(row, outcome)}
					/>
				{:else if row.status === 'failed'}
					{@render retry(row, 'Try again')}
				{/if}
				<Button
					kind="quiet"
					disabled={busy !== null}
					onclick={() => close(row)}
					aria-describedby="request-{row.id}"
					title={asks(row)
						? 'Closes its tab. The application stays in the tracker, where you can still say Sent or Not sent'
						: 'Takes it off this list'}
					class="whitespace-normal"
				>
					{asks(row) ? 'Close its tab, decide later' : 'Close'}
				</Button>
			</div>
			{@render error(row.id)}
		</div>
	</Row>
{/snippet}

<!-- Without anything to say it takes no place in the page. -->
<div role="status" class="flex flex-col gap-2 empty:absolute">
	{#each notices as notice (notice.id)}
		<div id="notice-{notice.id}" tabindex="-1" class="rounded-[18px] bg-card py-1 pl-[18px] pr-1">
			<div class="flex items-center gap-3">
				<p class="min-w-0 flex-1 break-words py-2.5 text-sm">{notice.text}</p>
				<Button kind="quiet" onclick={() => dismiss(notice.id)}>Dismiss</Button>
			</div>
			{#if notice.again}
				<div class="space-y-2 pb-2.5">
					{@render retry(notice.again, 'Prepare it again', notice)}
					{@render error(notice.again.id)}
				</div>
			{/if}
		</div>
	{/each}
</div>

{#if loadError}
	<Notice kind="bad">
		<div class="flex flex-wrap items-center gap-3">
			<p class="min-w-0 flex-1 break-words">The prepared forms could not be read. {loadError}</p>
			<Button kind="quiet" onclick={load}>Try again</Button>
		</div>
	</Notice>
{/if}

{#if read}
	<Lead then={after || undefined}>
		{headline}
		{#snippet actions()}<Button href="/tracker">Sent applications</Button>{/snippet}
	</Lead>
{/if}

{@render top?.()}

{#if groups.working.length}
	<Card title="Next in line">
		{#if pause && pause.reason !== 'filling' && !(pause.reason === 'form_model' && enabled === false)}
			<p class="break-words text-sm text-amber-600 dark:text-amber-400">{pause.message}</p>
		{/if}
		<Rows>
			{#each groups.working as row (row.id)}
				<Row
					title={row.title}
					sub="{row.company} · {row.handover ? 'held in its tab' : row.status === 'filling' ? 'filling now' : 'waits for its turn'}{row.auto_picked ? ' · picked by JobPilot' : ''}"
					bind:open={() => opened[row.id] || !!row.handover || !!errors[row.id], (value) => (opened[row.id] = value)}
				>
					{#snippet actions()}
						<Button
							kind="quiet"
							disabled={busy !== null}
							onclick={() => close(row)}
							aria-label="{row.status === 'filling' ? 'Stop' : 'Remove'} {row.title}"
						>
							{row.status === 'filling' ? 'Stop' : 'Remove'}
						</Button>
					{/snippet}
					<div class="space-y-2">
						{#if row.handover}<PhoneLink requestId={row.id} handover={row.handover} />{/if}
						<p class="break-words text-xs text-muted-foreground">Tab: {row.host}</p>
						{#if row.status === 'filling'}<StepTrace requestId={row.id} steps={row.steps} />{/if}
						{@render error(row.id)}
					</div>
				</Row>
			{/each}
		</Rows>
	</Card>
{/if}

{#if open.length}
	<Card title="Filled forms">
		<Rows>
			{#each open as row (row.id)}{@render form(row)}{/each}
		</Rows>
	</Card>
{/if}

{@render children?.()}

{#snippet unsent(row: PrepareRequest)}
	{@const reason = reasonText(row)}
	<Row title={row.title} sub="{row.company} · {brief(row) || 'not sent'}" side={day(row)} data-request={row.id}>
		<div class="space-y-3">
			<span id="request-{row.id}" class="sr-only">{row.title}</span>
			<p class="max-w-[72ch] break-words text-sm">{reason.text}</p>
			<p class="break-words text-xs text-muted-foreground">{row.host}</p>
			{#if reason.details}
				<Fold><p class="max-w-[72ch] break-words text-muted-foreground">{reason.details}</p></Fold>
			{/if}
			<StepTrace requestId={row.id} steps={row.steps} />
			<div class="flex flex-wrap items-start gap-2">
				{#if !row.auto_picked}{@render retry(row, 'Try again')}{/if}
				<Button
					kind="quiet"
					disabled={busy !== null}
					onclick={() => close(row)}
					aria-describedby="request-{row.id}"
					title={row.auto_picked ? 'Takes it off this list, and its next try too' : 'Takes it off this list'}
				>
					Close
				</Button>
			</div>
			{@render error(row.id)}
		</div>
	</Row>
{/snippet}

{#if notSent.length}
	<Card title="Not sent" sub="A form marked Not sent is tried once more after a day or an update.">
		<Rows>
			{#each notSent.slice(0, FIRST) as row (row.id)}{@render unsent(row)}{/each}
		</Rows>
		{#if notSent.length > FIRST}
			<Fold label="Earlier" count={notSent.length - FIRST}>
				<Rows>
					{#each notSent.slice(FIRST) as row (row.id)}{@render unsent(row)}{/each}
				</Rows>
			</Fold>
		{/if}
	</Card>
{/if}

{#if doubtful.length}
	<Card class="py-2.5 md:py-2.5">
		<Fold label="Forms that may have been sent" count={doubtful.length}>
			<Rows>
				{#each doubtful as row (row.id)}{@render form(row)}{/each}
			</Rows>
		</Fold>
	</Card>
{/if}
